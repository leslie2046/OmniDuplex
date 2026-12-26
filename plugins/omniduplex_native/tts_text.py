"""Streaming projection of assistant prose for speech, never for display/history."""
from html import unescape
from html.parser import HTMLParser

import regex

# Components can cross delta boundaries. Digits, '#' and '*' alone are text.
_EMOJI = regex.compile(
    r"[\p{Extended_Pictographic}\p{Regional_Indicator}"
    r"\p{Emoji_Modifier}\ufe0f\u20e3\U000e0020-\U000e007f]"
)
_KEYCAP = regex.compile(r"[#*0-9]\ufe0f?\u20e3")
_PICTOGRAPH = regex.compile(r"[\p{Extended_Pictographic}\p{Emoji_Modifier}]")
_HIDDEN_STYLE = regex.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important\s*)?(?:;|$)", regex.I
)
_BLOCK = frozenset("p div section article br li ul ol blockquote h1 h2 h3 h4 h5 h6 hr tr table pre".split())
_SKIP = frozenset("head script style template noscript svg pre iframe".split())
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


class SpeechText(HTMLParser):
    """One parser per response. Emit words immediately, defer only syntax and separators."""

    def __init__(self, *, markdown=True):
        super().__init__(convert_charrefs=False)
        self.markdown = markdown
        self.hidden = []
        self.after_emoji = False
        self.started = False
        self.separator = ""
        self.line_start = True
        self.previous = ""
        self.pending = ""
        self.label = False
        self.destination = 0
        self.fence = ""
        self.ticks = 0
        self.table = False
        self.out = []

    def feed(self, text, *, final=False):
        self.out.clear()
        if self.markdown:
            # Newer CPython defers parsing until an unfinished token doubles
            # in size. Promptly drain completed short tags/entities, while
            # retaining the parser's protection for long malformed input.
            if hasattr(self, "_parse_threshold") and self.rawdata:
                if final:
                    # Drain pending deltas even for an empty EOF. close() would
                    # emit a malformed trailing tag as ordinary spoken text.
                    self._parse_threshold = 0
                elif len(self.rawdata) <= 4096 and (">" in text or ";" in text):
                    self._parse_threshold = 1
            super().feed(text)
            # Never flush an unfinished HTML tag or URL as literal text.
            if final and self.rawdata.startswith("&"):
                self.handle_data(unescape(self.rawdata))  # e.g. AT&T at EOF
                self.rawdata = ""
            if final and self.pending == "!":
                self._emit("!")
        else:
            self._plain(text)
        return "".join(self.out)

    def _emit(self, ch):
        if ch.isspace():
            if ch == "\n":
                self.separator = "\n"
            elif not self.separator:
                self.separator = " "
            return
        if self.separator and self.started:
            self.out.append(self.separator)
        self.separator = ""
        self.out.append(ch)
        self.started = True

    def _break(self):
        self.separator = "\n"
        self.line_start = True
        self.table = self.label = False
        self.pending = self.previous = ""
        self.ticks = 0

    def handle_starttag(self, tag, attrs):
        if self.fence:
            return
        attr = dict(attrs)
        if (self.hidden or tag in _SKIP or "hidden" in attr
                or (attr.get("aria-hidden") or "").lower() == "true"
                or _HIDDEN_STYLE.search(attr.get("style") or "")):
            if tag not in _VOID:
                self.hidden.append(tag)
            return
        if tag in _BLOCK:
            self._break()
        if tag == "img" and attr.get("alt"):
            self.handle_data(attr["alt"])

    def handle_endtag(self, tag):
        if self.fence:
            return
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag in _BLOCK:
            self._break()
        elif tag in ("td", "th"):
            self.separator = "，"

    def handle_entityref(self, name):
        self.handle_data(unescape(f"&{name};"))

    def handle_charref(self, name):
        self.handle_data(unescape(f"&#{name};"))

    def handle_data(self, data):
        if not self.hidden:
            self._plain(data)

    def _plain(self, text):
        # Keep linguistic joiners (e.g. Indic scripts) outside emoji sequences.
        for ch in _KEYCAP.sub("", text):
            if ch == "\u200d" and self.after_emoji:
                continue
            if not ch.isascii() and _EMOJI.fullmatch(ch):
                if ch != "\ufe0f":
                    self.after_emoji = bool(_PICTOGRAPH.fullmatch(ch))
                continue
            self.after_emoji = False
            if self.markdown:
                self._markdown(ch)
            else:
                self.out.append(ch)

    def _markdown(self, ch):
        prev = self.previous
        self.previous = ch
        if ch == "\n":
            if self.pending == "!":
                self._emit("!")
            self.destination = 0
            self._break()
            return
        if self.fence:
            if self.line_start and ch == self.fence:
                self.ticks += 1
                if self.ticks == 3:
                    self.fence = ""
                    self._break()
            elif not ch.isspace():
                self.line_start = False
            return
        if self.destination:
            self.destination += (ch == "(") - (ch == ")")
            return
        if self.pending:
            mark, self.pending = self.pending, ""
            if mark == "]" and ch == "(":
                self.destination = 1
                return
            if mark == "!" and ch != "[":
                self._emit(mark)
            elif (mark == "_" and ch.isalnum()) or (mark in "*~" and ch.isdigit()):
                self._emit(mark)
            elif mark in "-+" and not ch.isspace() and ch != mark and not (self.table and ch in "|:"):
                self._emit(mark)
        if self.line_start:
            if ch.isspace() or ch in "#>*":
                return
            if ch in "`~":
                self.ticks = self.ticks + 1 if prev == ch else 1
                if self.ticks == 3:
                    self.fence = ch
                    self.line_start = False
                return
            if ch == "|":
                self.table = True
                return
            if self.table and ch == ":":
                return
            if ch in "-+":
                self.pending = ch
                return
            self.line_start = False
        if self.table and ch == "|":
            self.separator = "，"
        elif ch in "*~_`":
            if (ch == "_" and prev.isalnum()) or (ch in "*~" and prev.isdigit()):
                self.pending = ch
        elif ch == "!":
            self.pending = ch
        elif ch == "[":
            self.label = True
        elif ch == "]" and self.label:
            self.label = False
            self.pending = ch
        else:
            self._emit(ch)


def spoken_text(text, *, markdown=True):
    return SpeechText(markdown=markdown).feed(text, final=True).strip()
