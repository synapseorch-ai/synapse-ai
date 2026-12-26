"""A website chat's refused message shows one error: the server's own words (F1897).

`send` ends by saying "Something went wrong" when nothing answered the visitor. A refusal already said why ("too many
messages", a paused chat), so it counts as answered.
"""
from __future__ import annotations

from pathlib import Path

CHAT = Path(__file__).resolve().parents[3] / "frontend" / "src" / "app" / "embed" / "[key]" / "WidgetChat.tsx"


def test_a_refusal_counts_as_answered():
    source = CHAT.read_text()
    send = source[source.index("const send = useCallback("):]
    refused = send[send.index("if (!response.ok || !response.body) {"):]
    refused = refused[:refused.index("return;")]
    assert "seen.answered = true;" in refused and "detail ||" in refused
    assert "if (!seen.answered && !controller.signal.aborted)" in send, "the ending this keeps quiet"
