"""Text Chat Completions facade. No synthetic provider usage counts."""
import json
from core import require, valid_text


def parse(data):
    require(isinstance(data, dict) and set(data) <=
            {"model", "messages", "stream", "n", "stream_options"}, "unsupported_chat_fields")
    stream = data.get("stream", False)
    require(type(stream) is bool and type(data.get("n", 1)) is int and data.get("n", 1) == 1)
    if "stream_options" in data:
        require(stream and data["stream_options"] == {"include_usage":False}, "usage_unavailable")
    messages = data.get("messages")
    require(isinstance(messages, list) and 1 <= len(messages) <= 128, "invalid_messages")
    for part in messages:
        require(isinstance(part, dict) and set(part) == {"role", "content"} and
                part["role"] in ("system", "developer", "user", "assistant"), "text_messages_only")
        valid_text(part["content"], 32768, "invalid_message_content")
    require(messages[-1]["role"] == "user", "last_user_message_required")
    prompt = "Answer the final user turn of this supplied transcript.\n" + json.dumps(
        messages, ensure_ascii=False, separators=(",", ":"))
    return {"model":data.get("model"), "prompt":prompt}, stream


def completion(job, stream):
    meta = {"id":"chatcmpl-" + job["id"], "model":job["model"], "created":job["created_at"]}
    if not stream:
        return {**meta, "object":"chat.completion", "choices":[
            {"index":0, "message":{"role":"assistant", "content":job["output"]}, "finish_reason":"stop"}]}

    def frame(delta, reason=None):
        data = {**meta, "object":"chat.completion.chunk",
                "choices":[{"index":0, "delta":delta, "finish_reason":reason}]}
        return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"

    # Release nothing before the final result is durably recorded.
    return (frame({"role":"assistant"}) + frame({"content":job["output"]}) +
            frame({}, "stop") + "data: [DONE]\n\n").encode()
