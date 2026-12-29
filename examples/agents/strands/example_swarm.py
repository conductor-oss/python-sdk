"""Hook shared by the Strands swarm examples."""

from strands.hooks import AfterToolCallEvent, BeforeInvocationEvent, BeforeToolCallEvent, HookProvider, HookRegistry


class OneHandoff(HookProvider):
    """Ends an agent's turn at its first successful handoff.

    In a Strands swarm a handoff doesn't stop the agent that made it: the model is called again
    and can keep handing off until a time limit. It can also ask for several handoffs at once,
    and the swarm follows only the last. Give each agent its own instance, after any hook that
    blocks handoffs.
    """

    def __init__(self):
        self.handoff_id = None

    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BeforeInvocationEvent, self.start_turn)
        registry.add_callback(BeforeToolCallEvent, self.before_tool)
        registry.add_callback(AfterToolCallEvent, self.after_tool)

    def start_turn(self, event: BeforeInvocationEvent):
        self.handoff_id = None

    def before_tool(self, event: BeforeToolCallEvent):
        if event.tool_use["name"] != "handoff_to_agent" or event.cancel_tool:
            return
        if self.handoff_id is None:
            self.handoff_id = event.tool_use["toolUseId"]
        else:
            event.cancel_tool = "You have already handed off. Only one handoff is allowed per turn."

    def after_tool(self, event: AfterToolCallEvent):
        if event.tool_use["toolUseId"] != self.handoff_id:
            return
        if event.result["status"] == "success":
            event.agent.cancel(message=event.tool_use["input"].get("message"), after_current_tools=True)
        else:
            self.handoff_id = None
