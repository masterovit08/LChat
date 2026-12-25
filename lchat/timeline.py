"""Order agent events without duplicating text or saving raw tool calls."""


def append_text(message, kind, text, *, progress=False):
    if not text:
        return
    steps = message["steps"]
    if progress or not steps or steps[-1]["kind"] != kind or steps[-1].get("progress"):
        if message[kind]:
            message[kind] += "\n\n"
        steps.append({"kind": kind, "start": len(message[kind])})
        if progress:
            steps[-1]["progress"] = True
    message[kind] += text
    steps[-1]["end"] = len(message[kind])


def append_action(message, entry):
    actions = message.setdefault("actions", [])
    message["steps"].append({"kind": "action", "index": len(actions)})
    actions.append(entry)


def text_for(message, step):
    return message[step["kind"]][step["start"]:step["end"]]


def turns(message):
    """Replay only visible conversation, attributing clarification answers to the user."""
    steps = message.get("steps", [])
    if not any(step["kind"] == "question" for step in steps):
        yield message["role"], message["content"]
        return
    prose = []
    for step in steps:
        if step["kind"] == "content":
            prose.append(text_for(message, step))
        elif step["kind"] == "question":
            prose.append(step["question"])
            yield "assistant", "\n\n".join(prose)
            prose.clear()
            if step.get("answer"):
                yield "user", step["answer"]
    if prose:
        yield "assistant", "\n\n".join(prose)
