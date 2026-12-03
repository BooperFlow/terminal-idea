"""Helpers shared by the action modules."""
import re


def read_lines(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read().split('\n')
    except OSError:
        return []


IDENT_RE = re.compile(r'^(?!\d)[\w$]+$')  # Unicode: Java allows Cyrillic identifiers
