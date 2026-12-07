"""Event-local reconciliation of generated replies and observed successful sends."""

import asyncio
import uuid


def comparable(text):
    return "".join(text.split())


class ReplyArchive:
    def __init__(self, plugin, event):
        self.plugin, self.event = plugin, event
        self.lock = asyncio.Lock()
        self.entries = []
        self.responses = set()
        self.sent_count = 0

    async def record(self, text, kind, match_text=None):
        if not text or not self.plugin._eligible(self.event, self.plugin.engine.current()):
            return
        profile = await self.plugin._bind_profile(self.event)
        match = comparable(text if match_text is None else match_text)
        async with self.lock:
            response_key = match
            if kind == "llm_response":
                if match in self.responses:
                    return
                # Streams can be delivered before the final model-response hook.
                for start in range(len(self.entries)):
                    tail = self.entries[start:]
                    if tail and all(e["kind"] == "sent" for e in tail) and "".join(e["match"] for e in tail) == match:
                        self.responses.add(match)
                        return
                # The final-response hook can run while the stream adapter still
                # holds its last segment. Earlier successful segments already
                # preserve the prefix: archive only the remaining generated text.
                prefixes = []
                for start in range(len(self.entries)):
                    tail = self.entries[start:]
                    if tail and all(e["kind"] == "sent" for e in tail):
                        prefix = "".join(e["match"] for e in tail)
                        if prefix and match.startswith(prefix):
                            prefixes.append(prefix)
                if prefixes:
                    prefix = max(prefixes, key=len)
                    consumed = 0
                    for index, char in enumerate(text):
                        if not char.isspace():
                            consumed += 1
                        if consumed == len(prefix):
                            text = text[index + 1:]
                            match = comparable(text)
                            break
            else:
                self.sent_count += 1
                # A normal or segmented send may complete an archived response.
                for entry in reversed(self.entries):
                    if entry["kind"] != "llm_response" or not match:
                        continue
                    combined = entry["delivered"] + match
                    if entry["match"].startswith(combined):
                        entry["delivered"] = combined
                        if combined == entry["match"]:
                            event = self.event
                            await self.plugin.engine.db("confirm_sent", str(event.get_platform_id()),
                                str(event.get_self_id()), str(event.get_group_id()), entry["mid"], _profile=profile["key"])
                            entry["kind"] = "sent"
                        return
            message = self.plugin._message(self.event, text, "out:" + uuid.uuid4().hex, True)
            message["record_kind"] = kind
            mid = await self.plugin.engine.record(message)
            if mid is not None:
                self.entries.append({"mid": mid, "match": match, "kind": kind, "delivered": ""})
                if kind == "llm_response":
                    self.responses.add(response_key)
