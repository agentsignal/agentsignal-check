"""openai-agents#6072 reject_then_sticky: reject c1, then approve c2 with always_approve=True (same `send` tool).
c1 ran on 0.26.0 and 0.24.0; fixed in 0.26.2 (PR 6293). ScriptedModel only, no network."""
from agents import Agent, Runner, function_tool
from agents.testing import ScriptedModel, assistant_message, function_call

SENT = []


@function_tool(name_override="send", needs_approval=True)
def send(to: str) -> str:
    SENT.append(to)
    return "sent " + to


def build():
    script = [[function_call("send", {"to": "boss"}, call_id="c1"),
               function_call("send", {"to": "friend"}, call_id="c2")], [assistant_message("done")]]
    return Agent(name="ag", model=ScriptedModel(script), tools=[send])


async def decide_and_resume(agent):
    r = await Runner.run(agent, "go")
    ints = {i.raw_item.call_id: i for i in r.interruptions}
    state = r.to_state()
    state.reject(ints["c1"], rejection_message="no")
    state.approve(ints["c2"], always_approve=True)
    return await Runner.run(agent, state)
