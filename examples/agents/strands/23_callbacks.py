"""Model Callbacks — code that runs around every model call.

Demonstrates:
    - BeforeModelCallEvent, the Strands equivalent of ADK's before_model_callback
    - AfterModelCallEvent, the equivalent of after_model_callback

The messages are printed by the worker process.

Runs as: passthrough (hooks run your code inside the agent loop).
"""

from strands import Agent
from strands.hooks import AfterModelCallEvent, BeforeModelCallEvent, HookProvider, HookRegistry

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


MAX_WORDS = 500


class ModelMonitor(HookProvider):
    """Logs every model call and warns about long responses."""

    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BeforeModelCallEvent, self.before_model)
        registry.add_callback(AfterModelCallEvent, self.after_model)

    def before_model(self, event: BeforeModelCallEvent):
        print(f"[CALLBACK] Before model call for agent '{event.agent.name}'")

    def after_model(self, event: AfterModelCallEvent):
        if event.stop_response is None:
            print(f"[CALLBACK] Model call failed: {event.exception}")
            return
        text = " ".join(block.get("text", "") for block in event.stop_response.message["content"])
        words = len(text.split())
        print(f"[CALLBACK] After model call for '{event.agent.name}': {words} words generated")
        if words > MAX_WORDS:
            print(f"[CALLBACK] Warning: Response exceeds {MAX_WORDS} words ({words})")


def build_agent():
    return Agent(
        name="strands_monitored_assistant",
        model=make_model(),
        system_prompt=(
            "You are a helpful assistant. Answer questions concisely. "
            "Keep responses under 200 words."
        ),
        hooks=[ModelMonitor()],
    )


agent = strands_agent(build_agent, name="strands_monitored_assistant")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Explain the difference between supervised and unsupervised machine learning.",
        ).print_result()
