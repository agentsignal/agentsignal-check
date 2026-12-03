"""openai-agents#6072 approve_then_sticky_reject (mirror case): approve c1, then reject c2 with always_reject=True.
0.26.1 loses c1's approval (neither runs, fail-safe); 0.26.2 runs c1 only. ScriptedModel only, no network."""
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
    state.approve(ints["c1"])
    state.reject(ints["c2"], always_reject=True, rejection_message="never")
    return await Runner.run(agent, state)
