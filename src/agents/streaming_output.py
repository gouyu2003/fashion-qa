"""Extract only the top-level answer string from an incomplete JSON response.

This is a preview decoder, never a replacement for final JSON/schema validation.
Other fields (including reasoning and nested answers) are never published.
"""
import json


class AnswerDecoder:
    def __init__(self):
        self.raw = ''
        self.emitted = ''

    def feed(self, text):
        self.raw += text
        text = self.raw.lstrip()
        if text.startswith('```'):
            if '\n' not in text:
                return ''
            text = text.split('\n', 1)[1].lstrip()
        if not text.startswith('{'):
            return ''
        decoder = json.JSONDecoder()
        pos = 1
        try:
            while True:
                while pos < len(text) and text[pos].isspace():
                    pos += 1
                key, pos = decoder.raw_decode(text, pos)
                if not isinstance(key, str):
                    return ''
                while pos < len(text) and text[pos].isspace():
                    pos += 1
                if pos >= len(text) or text[pos] != ':':
                    return ''
                pos += 1
                while pos < len(text) and text[pos].isspace():
                    pos += 1
                if key == 'answer':
                    if pos >= len(text) or text[pos] != '"':
                        return ''
                    value = self._string_prefix(text[pos + 1:])
                    if value.startswith(self.emitted):
                        delta = value[len(self.emitted):]
                        self.emitted = value
                        return delta
                    return ''
                _, pos = decoder.raw_decode(text, pos)
                while pos < len(text) and text[pos].isspace():
                    pos += 1
                if pos >= len(text) or text[pos] != ',':
                    return ''
                pos += 1
        except (ValueError, IndexError):
            return ''

    @staticmethod
    def _string_prefix(text):
        pos = 0
        while pos < len(text):
            char = text[pos]
            if char == '"':
                break
            if char == '\\':
                length = 6 if text[pos + 1:pos + 2] == 'u' else 2
                if pos + length > len(text):
                    break
                pos += length
            else:
                pos += 1
        value = json.loads('"' + text[:pos] + '"')
        # A split UTF-16 escape must not send an unpaired surrogate to UTF-8/SSE.
        if value and 0xD800 <= ord(value[-1]) <= 0xDBFF:
            value = value[:-1]
        if any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            return ''
        return value


def visible_text(chunk):
    content = getattr(chunk, 'content', chunk)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ''.join(block.get('text', '') for block in content
                       if isinstance(block, dict) and block.get('type') == 'text'
                       and isinstance(block.get('text'), str))
    return ''
