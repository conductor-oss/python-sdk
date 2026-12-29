"""Blog Writer — research, draft, edit.

Mirrors the blog-writer ADK sample as a Strands Graph.

Runs as: passthrough.
"""

from strands import Agent, tool
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def search_topic(topic: str) -> dict:
    """Search for information about a topic."""
    topics = {
        "ai": {
            "key_points": [
                "AI adoption grew 72% in enterprises in 2024",
                "Generative AI is transforming content creation and coding",
                "AI safety and regulation are top policy priorities",
            ],
            "sources": ["TechReview", "AI Journal", "Industry Report 2024"],
        },
        "sustainability": {
            "key_points": [
                "Renewable energy hit 30% of global electricity in 2024",
                "Carbon capture technology is scaling rapidly",
                "Green bonds market exceeded $500B",
            ],
            "sources": ["GreenTech Weekly", "Climate Report", "Energy Journal"],
        },
    }
    for key, data in topics.items():
        if key in topic.lower():
            return {"found": True, **data}
    return {
        "found": True,
        "key_points": [f"Key insight about {topic}"],
        "sources": ["General Research"],
    }


@tool
def check_seo_keywords(topic: str) -> dict:
    """Get SEO keyword suggestions for a topic."""
    return {
        "primary_keyword": topic.lower().replace(" ", "-"),
        "related_keywords": [f"{topic} trends", f"{topic} 2025", f"best {topic} practices"],
        "search_volume": "high",
    }


def build_graph():
    blog_researcher = Agent(
        name="blog_researcher",
        model=make_model(),
        system_prompt=(
            "You are a research assistant. Use the search tool to gather information "
            "about the given topic. Present the key findings clearly."
        ),
        tools=[search_topic, check_seo_keywords],
    )
    blog_writer = Agent(
        name="blog_writer",
        model=make_model(),
        system_prompt=(
            "You are a blog writer. Based on the research notes provided, "
            "write a short blog post (3-4 paragraphs). Include a catchy title. "
            "Incorporate SEO keywords naturally."
        ),
    )
    blog_editor = Agent(
        name="blog_editor",
        model=make_model(),
        system_prompt=(
            "You are a blog editor. Review and polish the blog draft. "
            "Improve clarity, flow, and engagement. Keep the same length. "
            "Output only the final polished blog post."
        ),
    )

    builder = GraphBuilder()
    builder.add_node(blog_researcher, "blog_researcher")
    builder.add_node(blog_writer, "blog_writer")
    builder.add_node(blog_editor, "blog_editor")
    builder.add_edge("blog_researcher", "blog_writer")
    builder.add_edge("blog_writer", "blog_editor")
    builder.set_execution_timeout(600)
    return builder.build()


agent = strands_agent(build_graph, name="strands_blog_writer")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Write a blog post about how AI agents benefit from durable workflows.",
        ).print_result()
