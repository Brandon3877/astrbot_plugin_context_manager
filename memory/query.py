"""Literal query grammar: whitespace is AND, tightly joined slash runs are OR."""

import re
from dataclasses import dataclass


class QueryError(ValueError):
    """The message is a key in the bilingual notice table."""


@dataclass(frozen=True)
class Literal:
    pattern: re.Pattern
    anchors: tuple

    def find(self, text):
        match = self.pattern.search(text)
        return match.start() if match else -1


@dataclass(frozen=True)
class Group:
    children: tuple
    disjunction: bool
    anchors: tuple

    def find(self, text):
        first = -1
        for child in self.children:
            position = child.find(text)
            if self.disjunction and position >= 0:
                return position
            if not self.disjunction and position < 0:
                return -1
            if first == -1:
                first = position
        return first


def combine(children, disjunction):
    if len(children) == 1:
        return children[0]
    # A match must have at least one of these existing index keys. The full
    # expression still decides every hit. An unindexed OR arm disables pruning.
    sets = [child.anchors for child in children]
    if disjunction:
        anchors = tuple(dict.fromkeys(k for keys in sets for k in keys)) if all(sets) else ()
    else:
        anchors = min((keys for keys in sets if keys), key=len, default=())
    return Group(tuple(children), disjunction, anchors)


SYNTAX = "Check the groups and quotes. Use spaces for AND and a//b for OR."


class Parser:
    def __init__(self, text):
        self.text = text
        self.i = 0

    def spaces(self):
        while self.i < len(self.text) and self.text[self.i].isspace():
            self.i += 1

    def slash_end(self):
        end = self.i
        while end < len(self.text) and self.text[end] == "/":
            end += 1
        return end

    def joins(self, end):
        # Called at the start of a complete slash run, after a left operand.
        return (end - self.i >= 2 and end < len(self.text)
                and not self.text[end].isspace() and self.text[end] not in ")]")

    def group(self, close="", depth=0):
        if depth > 32:
            raise QueryError("Use up to 32 nested groups.")
        operands = []
        self.spaces()
        while self.i < len(self.text) and self.text[self.i] not in ")]":
            choices = [self.atom(depth)]
            while self.i < len(self.text) and self.text[self.i] == "/":
                end = self.slash_end()
                if not self.joins(end):
                    break
                self.i = end
                choices.append(self.atom(depth))
            operands.append(combine(choices, True))
            if self.i < len(self.text) and self.text[self.i] not in ")]":
                if not self.text[self.i].isspace():
                    raise QueryError(SYNTAX)
                self.spaces()
        if not operands or self.text[self.i:self.i+1] != close:
            raise QueryError(SYNTAX)
        self.i += len(close)
        return combine(operands, False)

    def atom(self, depth):
        text = self.text
        start = self.i
        mark = text[start]
        if mark in "([":
            self.i += 1
            return self.group(")" if mark == "(" else "]", depth + 1)
        parts = []
        bare = self.i
        while self.i < len(text):
            char = text[self.i]
            if char.isspace() or char in "()[]":
                break
            if char == "/":
                end = self.slash_end()
                if self.i > start and self.joins(end):
                    break
                self.i = end
            elif char in ("'", '"') and (self.i == start or text[self.i - 1] == "/"):
                if bare < self.i:
                    parts.append((text[bare:self.i], False))
                parts.append((self.quoted(char), char == '"'))
                bare = self.i
            else:
                self.i += 1
        if bare < self.i:
            parts.append((text[bare:self.i], False))
        value = "".join(part for part, _ in parts)
        # Only edges touching ASCII letters, numbers or underscores need word
        # boundaries. Thus Steam also matches next to Chinese characters.
        ident = r"[A-Za-z0-9_]"
        pattern = "".join(re.escape(part) if sensitive else f"(?i:{re.escape(part)})"
                          for part, sensitive in parts)
        if re.fullmatch(ident, value[0]):
            pattern = f"(?<!{ident})" + pattern
        if re.fullmatch(ident, value[-1]):
            pattern += f"(?!{ident})"
        # Han pairs already exist in all plugin-created keyword indexes.
        pair = re.search(r"[\u3400-\u9fff]{2}", value)
        return Literal(re.compile(pattern), (pair[0],) if pair else ())

    def quoted(self, mark):
        chars = []
        self.i += 1
        while self.i < len(self.text) and self.text[self.i] != mark:
            if self.text[self.i] == "\\" and self.text[self.i+1:self.i+2] in (mark, "\\"):
                self.i += 1
            chars.append(self.text[self.i])
            self.i += 1
        if self.i == len(self.text) or not chars:
            raise QueryError(SYNTAX)
        self.i += 1
        return "".join(chars)


def parse_query(text):
    if len(text) > 2000:
        raise QueryError("Shorten the query to 2000 characters.")
    return Parser(text).group() if text.strip() else None
