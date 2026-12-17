from video_agent.backends import text_tool_calls


def test_inkling_markup_is_parsed_into_calls():
    raw = (
        "<|message_model|><|content_thinking|>Plan.<|end_message|>"
        '<|message_model|>workspace_read<|content_invoke_tool_json|>{"name": "workspace_read", '
        '"args": {"path": "a.txt"}}<|end_message|>'
    )
    text, thinking, calls = text_tool_calls(raw)
    assert text == "" and thinking == "Plan."
    assert [(c["name"], c["arguments"]) for c in calls] == [("workspace_read", '{"path": "a.txt"}')]


def test_plain_text_and_final_reply_unchanged():
    assert text_tool_calls("plain") == ("plain", "", [])
    assert text_tool_calls("<|message_model|><|content_text|>Done.<|end_message|>")[0] == "Done."


def test_grammar_schema_drops_conditionals_but_keeps_property_names():
    from video_agent.backends import grammar_schema

    s = {
        "type": "object",
        "properties": {"then": {"type": "string"}, "n": {"type": "number", "minimum": 4}},
        "allOf": [{"if": {"required": ["c"]}, "then": {"properties": {"n": {"minimum": 10}}}}],
    }
    g = grammar_schema(s)
    assert "allOf" not in g
    assert g["properties"]["then"] == {"type": "string"}
    assert g["properties"]["n"]["minimum"] == 4
    assert "allOf" in s  # the original (used for validation) is untouched


def test_stream_error_event_raises_instead_of_empty_reply():
    import httpx
    import pytest

    from video_agent.backends import OpenAICompatBackend

    def handler(req):
        body = 'event: error\ndata: {"error":{"message":"Unimplemented keys: [\\"if\\"]"}}\n\n'
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    b = OpenAICompatBackend("http://x", "m", transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match="Unimplemented keys"):
        b.chat([{"role": "user", "content": "hi"}], {"type": "object"})
