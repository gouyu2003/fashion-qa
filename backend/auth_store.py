"""SQLite accounts, login throttling and revocable browser sessions."""
from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import os
import secrets
from time import time
from urllib.parse import urlsplit
from uuid import uuid4


SESSION_SECONDS = 8 * 60 * 60
ADMIN_ACCOUNT = ('admin', 'admin', 'admin123')
LOCAL_MEMBER_ACCOUNT = ('user', 'user', 'user123')
LEGACY_MEMBER_ACCOUNT = ('demo', 'user', 'demo123')
DEMO_PASSWORDS = frozenset(account[2] for account in (ADMIN_ACCOUNT, LOCAL_MEMBER_ACCOUNT, LEGACY_MEMBER_ACCOUNT))


class AuthError(Exception):
    def __init__(self, status, detail, retry_after=None):
        super().__init__(detail)
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class AuthSettings:
    enterprise: bool
    origins: frozenset[str]
    allow_private_clients: bool = False

    @classmethod
    def from_environment(cls):
        mode = os.getenv('MAQA_AUTH_MODE', 'local-demo')
        if mode == 'local-demo':
            ports = (int(os.getenv('MAQA_DEV_WEB_PORT', '5273')), int(os.getenv('MAQA_DEV_API_PORT', '8100')))
            if any(not 1 <= port <= 65535 for port in ports):
                raise RuntimeError('本机开发端口必须在 1–65535 之间。')
            allow_private = os.getenv('MAQA_LOCAL_ALLOW_CONTAINER_ACCESS', '0') == '1'
            return cls(
                False,
                frozenset(f'http://{host}:{port}' for host in ('localhost', '127.0.0.1') for port in ports),
                allow_private,
            )
        if mode != 'enterprise':
            raise RuntimeError('MAQA_AUTH_MODE 必须是 local-demo 或 enterprise。')
        origin = urlsplit(os.getenv('MAQA_AUTH_ORIGIN', ''))
        if origin.scheme != 'https' or not origin.hostname or origin.username or origin.password or origin.path not in ('', '/') or origin.query or origin.fragment:
            raise RuntimeError('企业模式需要设置 HTTPS 的 MAQA_AUTH_ORIGIN。')
        return cls(True, frozenset({f'{origin.scheme}://{origin.netloc}'}), False)


def is_loopback(host):
    try:
        ip = ipaddress.ip_address(host)
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        return ip.is_loopback
    except ValueError:
        return False


def is_allowed_local_client(host, *, allow_private=False):
    try:
        ip = ipaddress.ip_address(host)
        ip = getattr(ip, 'ipv4_mapped', None) or ip
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if not allow_private:
        return False
    return (ip.is_private or ip.is_link_local) and not ip.is_multicast and not ip.is_unspecified


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3,
                          dklen=32, maxmem=64 * 1024 * 1024)


def digest_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


class AuthStore:
    def __init__(self, repository, settings):
        self.repository = repository
        self.settings = settings

    def initialize(self):
        with self.repository._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL CHECK(role IN ('admin','user')),
                enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                salt BLOB NOT NULL, password_hash BLOB NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS auth_sessions (
                digest TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL)""")
            db.execute('CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id)')
            db.execute("""CREATE TABLE IF NOT EXISTS login_failures (
                username TEXT NOT NULL, ip TEXT NOT NULL, count INTEGER NOT NULL,
                blocked_until INTEGER NOT NULL, updated_at INTEGER NOT NULL, PRIMARY KEY(username,ip))""")
            if self.settings.enterprise:
                for row in db.execute("SELECT * FROM users WHERE username IN ('admin','demo','user')"):
                    if any(self._matches(row, weak) for weak in DEMO_PASSWORDS):
                        raise RuntimeError(f"请先更换 {row['username']} 的本机演示密码。")
                member_account = LEGACY_MEMBER_ACCOUNT
            else:
                self._rename_local_member(db)
                member_account = LOCAL_MEMBER_ACCOUNT
            for username, role, default in (ADMIN_ACCOUNT, member_account):
                if db.execute('SELECT 1 FROM users WHERE username=?', (username,)).fetchone():
                    continue
                password = default
                if self.settings.enterprise:
                    password = os.getenv(f'MAQA_BOOTSTRAP_{username.upper()}_PASSWORD', '')
                    if not 8 <= len(password) <= 128 or password in DEMO_PASSWORDS:
                        raise RuntimeError(f'请为 {username} 配置 8–128 位的独立初始密码。')
                    if password == os.getenv('MAQA_BOOTSTRAP_DEMO_PASSWORD' if role == 'admin' else 'MAQA_BOOTSTRAP_ADMIN_PASSWORD'):
                        raise RuntimeError('两个预置账号必须使用不同的企业初始密码。')
                self._insert(db, username, role, password)
            return db.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]

    def _rename_local_member(self, db):
        old_name, role, old_password = LEGACY_MEMBER_ACCOUNT
        new_name, _, new_password = LOCAL_MEMBER_ACCOUNT
        if db.execute('SELECT 1 FROM users WHERE username=?', (new_name,)).fetchone():
            return
        member = db.execute('SELECT * FROM users WHERE username=? AND role=?', (old_name, role)).fetchone()
        if member is None or not self._matches(member, old_password):
            return
        salt = secrets.token_bytes(16)
        db.execute('UPDATE users SET username=?, salt=?, password_hash=? WHERE id=?',
                   (new_name, salt, password_hash(new_password, salt), member['id']))
        db.execute('DELETE FROM auth_sessions WHERE user_id=?', (member['id'],))
        db.execute('DELETE FROM login_failures WHERE username IN (?,?)', (old_name, new_name))

    @staticmethod
    def _public(row):
        return {**{key: row[key] for key in ('id', 'username', 'role')}, 'enabled': bool(row['enabled'])}

    @staticmethod
    def _insert(db, username, role, password):
        user_id, salt = uuid4().hex, secrets.token_bytes(16)
        db.execute('INSERT INTO users (id,username,role,salt,password_hash) VALUES (?,?,?,?,?)',
                   (user_id, username, role, salt, password_hash(password, salt)))
        return user_id

    @staticmethod
    def _matches(row, password):
        candidate = password_hash(password, row['salt'] if row else bytes(16))
        return row is not None and hmac.compare_digest(candidate, row['password_hash'])

    def login(self, username, password, ip, previous_token):
        key = (username, ip)
        with self.repository._connection() as db:
            self._check_throttle(db, key, int(time()))
            user = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        verified = self._matches(user, password)
        with self.repository._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            now = int(time())
            failure = self._check_throttle(db, key, now)
            current = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
            if verified and current and current['enabled'] and current['password_hash'] == user['password_hash']:
                db.execute('DELETE FROM login_failures WHERE username=? AND ip=?', key)
                db.execute('DELETE FROM auth_sessions WHERE expires_at<=? OR digest=?',
                           (now, digest_token(previous_token)))
                token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                expires_at = now + SESSION_SECONDS
                db.execute('INSERT INTO auth_sessions VALUES (?,?,?,?)',
                           (digest_token(token), current['id'], csrf, expires_at))
                return token, {'user': self._public(current), 'csrf_token': csrf, 'expires_at': expires_at}
            count = failure['count'] + 1 if failure and not failure['blocked_until'] else 1
            blocked = now + 60 if count >= 5 else 0
            db.execute('DELETE FROM login_failures WHERE updated_at<?', (now - 86400,))
            db.execute('INSERT OR REPLACE INTO login_failures VALUES (?,?,?,?,?)', (*key, count, blocked, now))
        if blocked:
            raise AuthError(429, '登录尝试过多，请稍后再试。', 60)
        raise AuthError(401, '用户名或密码错误。')

    @staticmethod
    def _check_throttle(db, key, now):
        row = db.execute('SELECT * FROM login_failures WHERE username=? AND ip=?', key).fetchone()
        if row and row['blocked_until'] > now:
            raise AuthError(429, '登录尝试过多，请稍后再试。', row['blocked_until'] - now)
        return row if row and row['updated_at'] >= now - 86400 else None

    def session(self, token):
        if not token or len(token) != 43:
            return None
        with self.repository._connection() as db:
            row = db.execute('SELECT u.id, u.username, u.role, u.enabled, s.csrf_token, s.expires_at FROM auth_sessions s '
                             'JOIN users u ON u.id=s.user_id WHERE s.digest=? AND u.enabled=1 AND s.expires_at>?',
                             (digest_token(token), int(time()))).fetchone()
        return {'user': self._public(row), 'csrf_token': row['csrf_token'], 'expires_at': row['expires_at']} if row else None

    def logout(self, token):
        with self.repository._connection() as db:
            db.execute('DELETE FROM auth_sessions WHERE digest=?', (digest_token(token),))

    def users(self):
        with self.repository._connection() as db:
            return [self._public(row) for row in db.execute('SELECT * FROM users ORDER BY username')]

    def create_user(self, username, role, password):
        self._validate_password(password)
        with self.repository._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM users WHERE username=?', (username,)).fetchone():
                raise AuthError(409, '用户名已存在。')
            return self._public(self._user(db, self._insert(db, username, role, password)))

    @staticmethod
    def _user(db, user_id):
        row = db.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
        if row is None:
            raise AuthError(404, '账号不存在。')
        return row

    def set_enabled(self, user_id, enabled):
        with self.repository._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            user = self._user(db, user_id)
            if not enabled and user['role'] == 'admin' and user['enabled'] and not db.execute(
                "SELECT 1 FROM users WHERE role='admin' AND enabled=1 AND id<>?", (user_id,)
            ).fetchone():
                raise AuthError(409, '必须保留一个启用的管理员。')
            db.execute('UPDATE users SET enabled=? WHERE id=?', (enabled, user_id))
            if not enabled:
                db.execute('DELETE FROM auth_sessions WHERE user_id=?', (user_id,))
            return self._public(self._user(db, user_id))

    def _validate_password(self, password):
        if self.settings.enterprise and password in DEMO_PASSWORDS:
            raise AuthError(422, '企业账号请使用自定义密码。')

    def set_password(self, user_id, password, current_password=None):
        self._validate_password(password)
        with self.repository._connection() as db:
            user = self._user(db, user_id)
        if current_password is not None and not self._matches(user, current_password):
            raise AuthError(403, '原密码不正确。')
        salt = secrets.token_bytes(16)
        hashed = password_hash(password, salt)
        with self.repository._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            latest = self._user(db, user_id)
            if current_password is not None and (not latest['enabled'] or latest['password_hash'] != user['password_hash']):
                raise AuthError(409, '账号状态已改变，请重新登录。')
            db.execute('UPDATE users SET salt=?, password_hash=? WHERE id=?', (salt, hashed, user_id))
            db.execute('DELETE FROM auth_sessions WHERE user_id=?', (user_id,))
            db.execute('DELETE FROM login_failures WHERE username=?', (user['username'],))
