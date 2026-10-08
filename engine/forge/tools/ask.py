"""AskUser (INTERFACES.md section 8).

Headless (`ctx.interactive` false) the tool fails with a reason the loop and
the model can act on. Interactive, it calls the context's `ask` channel. It
never waits on anything it does not have.
"""

from __future__ import annotations

from forge.tools.base import ToolContext, ToolResult, ToolSpec, failure

HEADLESS_REASON = (
    "AskUser is unavailable: this session is headless, no user is attached and nothing will answer. Do not wait. "
    "If the question is material, record it with Lord (command='task', args=['assume', '<assumption>', '--material'] "
    "or args=['ask', '<question>']) and stop with the question in your final answer; if it is cosmetic, take the "
    "most conservative reading and say which one you took."
)


def ask_user(ctx: ToolContext, args: dict) -> ToolResult:
    question = args["question"].strip()
    options = [str(o) for o in args.get("options", [])]
    if not question:
        return failure("AskUser refused: question is empty")
    if not ctx.interactive:
        return failure(HEADLESS_REASON, question=question, options=options, headless=True)
    if ctx.ask is None:
        return failure("AskUser is unavailable: the session is interactive but no input channel is attached; proceed as if headless",
                       question=question, options=options)
    try:
        answer = ctx.ask(question, options)
    except Exception as exc:  # the channel is foreign code; its failure is information, not a crash
        return failure(f"AskUser failed: the input channel raised {type(exc).__name__}: {exc}", question=question)
    answer = "" if answer is None else str(answer)
    if options and answer not in options:
        return ToolResult(text=f"User answered: {answer!r} (not one of the offered options)", data={"answer": answer, "options": options})
    return ToolResult(text=f"User answered: {answer}", data={"answer": answer, "options": options})


SPECS: list[ToolSpec] = [
    ToolSpec(
        name="AskUser", read_only=True, handler=ask_user,
        description="Ask the user one question and return the answer. options, when given, are the choices offered. "
                    "In a headless session this fails immediately with instructions; it never waits.",
        parameters={"type": "object", "properties": {
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
        }, "required": ["question"]},
    ),
]
