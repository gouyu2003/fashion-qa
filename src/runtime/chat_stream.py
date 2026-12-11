"""Durable chat-only answer previews, separate from workflow trace events."""
import json
from threading import RLock
from time import monotonic

from src.observability import utcnow


class ChatAnswerStream:
    def __init__(self, repository, run_id):
        self.repository, self.run_id = repository, run_id
        self.lock = RLock()
        self.pending = {}
        self.last_flush = {}

    def _write(self, event_type, part, text):
        # The transaction also prevents late chunks after cancellation/watchdog settlement.
        with self.repository._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''INSERT INTO chat_answer_events(run_id, sequence, event_type, timestamp, payload_json)
                SELECT ?, COALESCE((SELECT MAX(sequence)+1 FROM chat_answer_events WHERE run_id=?),0), ?, ?, ?
                WHERE EXISTS(SELECT 1 FROM runs WHERE run_id=? AND status='running')''',
                (self.run_id, self.run_id, event_type, utcnow(),
                 json.dumps({'part': part, 'text': text}, ensure_ascii=False), self.run_id))

    def reset(self, part):
        with self.lock:
            self.pending[part] = ''
            self.last_flush[part] = 0
            self._write('answer_reset', part, '')

    def delta(self, part, text):
        if not text:
            return
        with self.lock:
            self.pending[part] = self.pending.get(part, '') + text
            if monotonic() - self.last_flush.get(part, 0) >= .04 or len(self.pending[part]) >= 128:
                self.flush(part)

    def flush(self, part):
        with self.lock:
            text = self.pending.pop(part, '')
            if text:
                self._write('answer_delta', part, text)
                self.last_flush[part] = monotonic()

    def replace(self, part, text):
        with self.lock:
            self.pending.pop(part, None)
            self._write('answer_done', part, text)


def answer_events(repository, run_id, after):
    with repository._connection() as db:
        rows = db.execute('''SELECT sequence, event_type, timestamp, payload_json FROM chat_answer_events
            WHERE run_id=? AND sequence>? ORDER BY sequence''', (run_id, after)).fetchall()
    return [{'answer_sequence': row['sequence'], 'type': row['event_type'], 'run_id': run_id,
             'timestamp': row['timestamp'], 'payload': json.loads(row['payload_json'])} for row in rows]
