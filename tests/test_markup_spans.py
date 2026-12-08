"""Outgoing XEP-0394 markup: one span per match, one child per span, offsets
over the formatted text only.

Clients that render ``urn:xmpp:markup:0`` (Conversations, Dino, gajim, the
Vacuum-IM fork) draw exactly what the spans say, so a duplicated span or a span
that also covers the ``**``/backtick delimiters shows up as empty or doubled
formatting — or as code with the backticks still visible.
"""
from slixmpp.xmlstream import ET

from test_voice_notes import adapter

NS = "{urn:xmpp:markup:0}"


def _markup(body: str):
    bot = object.__new__(adapter.XmppAdapter)
    return bot._build_markup(body)


def _wire(body: str):
    markup = _markup(body)
    assert markup is not None, f"no markup produced for {body!r}"
    return ET.fromstring(str(markup))


def test_each_match_produces_exactly_one_span_with_one_child():
    body = "жирный **текст** и код `x=1`"
    root = _wire(body)

    spans = root.findall(NS + "span")
    assert len(spans) == 2, "a span must be emitted once, not twice"

    emphasis, code = spans
    # "жирный " is 7 characters, so "**текст**" spans 7..16 and the text it
    # emphasizes is 9..14 — the span excludes the asterisks, which stay in the
    # body and must not be styled.
    assert (emphasis.get("start"), emphasis.get("end")) == ("9", "14")
    # Exactly one child: the element constructor already attaches it to the
    # span, appending its .xml again puts a second, empty one next to it.
    assert len(emphasis.findall(NS + "emphasis")) == 1

    code_children = code.findall(NS + "code")
    assert len(code_children) == 1


def test_code_span_covers_the_text_but_not_the_backticks():
    body = "жирный **текст** и код `x=1`"
    root = _wire(body)
    code = root.findall(NS + "span")[1]

    start, end = int(code.get("start")), int(code.get("end"))
    assert body[start:end] == "x=1", "the delimiters must stay outside the span"
    assert body[start - 1] == "`" and body[end] == "`"


def test_double_backtick_code_span_uses_the_same_rule():
    body = "значение ``a b`` в конце"
    root = _wire(body)
    spans = root.findall(NS + "span")
    assert len(spans) == 1
    start, end = int(spans[0].get("start")), int(spans[0].get("end"))
    assert body[start:end] == "a b"


def test_fenced_block_is_one_block_code_and_no_inline_code_inside_it():
    body = "текст\n```\nprint(1)\n```\nещё текст"
    root = _wire(body)

    blocks = root.findall(NS + "bcode")  # XEP-0394 names the element <bcode/>
    assert len(blocks) == 1
    assert len(root.findall(NS + "span")) == 0, "a fence is not an inline code span"


def test_plain_text_produces_no_markup_element():
    assert _markup("просто текст без разметки") is None


def test_emphasis_span_covers_the_text_but_not_the_delimiters():
    body = "жирный **текст** и код `x=1`"
    root = _wire(body)
    emphasis = root.findall(NS + "span")[0]

    start, end = int(emphasis.get("start")), int(emphasis.get("end"))
    assert body[start:end] == "текст", "the ** must stay outside the span"
    assert body[start - 2:start] == "**" and body[end:end + 2] == "**"


def test_underscore_emphasis_uses_the_same_rule():
    body = "__bold__ plus **strong**"
    root = _wire(body)
    spans = root.findall(NS + "span")
    assert len(spans) == 2

    for span, text, delim in zip(spans, ("bold", "strong"), ("__", "**")):
        start, end = int(span.get("start")), int(span.get("end"))
        assert body[start:end] == text
        assert body[start - 2:start] == delim and body[end:end + 2] == delim
        assert len(span.findall(NS + "emphasis")) == 1

