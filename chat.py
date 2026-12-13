"""Text Chat Completions facade. No synthetic provider usage counts."""
import json
from core import PROMPT_BYTES, require, valid_text

# Controls that stock OpenAI clients send by default. They are accepted and not applied:
# the app behind this endpoint exposes none of them.
IGNORED = ("temperature", "top_p", "max_tokens", "max_completion_tokens", "stop", "seed",
           "frequency_penalty", "presence_penalty", "logit_bias", "user", "metadata", "store",
           "service_tier", "reasoning_effort")
FIELDS = {"model", "messages", "stream", "n", "stream_options", "tools", "tool_choice",
          "response_format", *IGNORED}
INTRO = ("The task is to write the next assistant message of the conversation below, in reply to its last "
         "user message. The system and developer messages are the requester's standing instructions, and "
         "the earlier turns are context. Give the reply alone.\n")


def text_of(content):
    """A string, or the text parts stock clients use for plain text."""
    if isinstance(content, list):
        require(content and all(isinstance(p, dict) and p.keys() == {"type", "text"}
                                and p["type"] == "text" and isinstance(p["text"], str)
                                for p in content), "text_messages_only")
        return "\n".join(p["text"] for p in content)
    return content


def parse(data):
    require(isinstance(data, dict) and set(data) <= FIELDS, "unsupported_chat_fields")
    require(data.get("tools") in (None, []) and data.get("tool_choice") in (None, "none", "auto"),
            "tools_unsupported")
    require(data.get("response_format") in (None, {"type":"text"}), "response_format_unsupported")
    stream = data.get("stream", False)
    require(type(stream) is bool and type(data.get("n", 1)) is int and data.get("n", 1) == 1)
    if "stream_options" in data:
        options = data["stream_options"]
        # A usage request is accepted. No usage is reported, because none is known.
        require(stream and isinstance(options, dict) and options.keys() <= {"include_usage"}
                and all(type(v) is bool for v in options.values()), "invalid_stream_options")
    messages = data.get("messages")
    require(isinstance(messages, list) and 1 <= len(messages) <= 128, "invalid_messages")
    turns = []
    for part in messages:
        require(isinstance(part, dict) and set(part) == {"role", "content"} and
                part["role"] in ("system", "developer", "user", "assistant"), "text_messages_only")
        # Size is judged once for the whole transcript, below. A request body is far smaller.
        turns.append({**part, "content":valid_text(text_of(part["content"]), 1 << 20,
                                                    "invalid_message_content")})
    require(turns[-1]["role"] == "user", "last_user_message_required")
    prompt = INTRO + json.dumps(turns, ensure_ascii=False, separators=(",", ":"))
    # Name the overflow the way OpenAI clients expect, so a host can shorten its history.
    require(len(prompt.encode()) <= PROMPT_BYTES, "context_length_exceeded")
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


def canonical(request):
    """The request with each message respelled as role, then content, so two spellings of one
    conversation are one request. Only for a request without a key: a keyed request keeps
    the bytes its stored fingerprint was made from."""
    turns = json.loads(request["prompt"][len(INTRO):])
    prompt = INTRO + json.dumps([{"role":t["role"], "content":t["content"]} for t in turns],
                                ensure_ascii=False, separators=(",", ":"))
    return {**request, "prompt":prompt}


def stream_error(body):
    """The event OpenAI clients raise on. No [DONE] follows a failed stream."""
    return ("data: " + json.dumps(body, ensure_ascii=False) + "\n\n").encode()
