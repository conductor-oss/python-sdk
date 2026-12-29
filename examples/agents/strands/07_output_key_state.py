"""Output Key State — passing one agent's result to the next by name.

Demonstrates:
    - Graph node ids as named results, the Strands equivalent of ADK's output_key
    - A node that reads the results of two earlier nodes

Each node's prompt contains the original task plus "From <node id>: ..." for every node
with an edge into it.

Runs as: passthrough.
"""

from strands import Agent, tool
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_graph import wait_for
from example_model import make_model


@tool
def analyze_data(dataset: str) -> dict:
    """Analyze a dataset and return key statistics.

    Args:
        dataset: Name of the dataset to analyze.

    Returns:
        Dictionary with analysis results.
    """
    datasets = {
        "sales_q4": {
            "total_revenue": "$2.3M",
            "growth_rate": "12%",
            "top_product": "Widget Pro",
            "avg_order_value": "$156",
        },
        "user_engagement": {
            "daily_active_users": "45,000",
            "avg_session_duration": "8.5 min",
            "retention_rate": "72%",
            "churn_rate": "5.2%",
        },
    }
    return datasets.get(dataset.lower(), {"error": f"Dataset '{dataset}' not found"})


@tool
def generate_chart_description(metric: str, value: str) -> dict:
    """Generate a description for a chart visualization.

    Args:
        metric: The metric being visualized.
        value: The current value of the metric.

    Returns:
        Dictionary with chart configuration.
    """
    return {
        "chart_type": "bar" if "%" not in value else "gauge",
        "metric": metric,
        "value": value,
        "recommendation": f"Track {metric} weekly for trend analysis.",
    }


def build_graph():
    analyst = Agent(
        name="data_analyst",
        model=make_model(),
        system_prompt=(
            "You are a data analyst. Use the analyze_data tool to examine datasets. "
            "Provide a clear summary of the key findings."
        ),
        tools=[analyze_data],
    )
    visualizer = Agent(
        name="chart_designer",
        model=make_model(),
        system_prompt=(
            "You are a data visualization expert. Based on the analysis results, "
            "suggest appropriate visualizations. Use the generate_chart_description "
            "tool for each key metric."
        ),
        tools=[generate_chart_description],
    )
    coordinator = Agent(
        name="report_coordinator",
        model=make_model(),
        system_prompt=(
            "You are a report coordinator. Combine the analysis results and the chart "
            "suggestions into a final executive summary."
        ),
    )

    builder = GraphBuilder()
    builder.add_node(analyst, "analysis_results")
    builder.add_node(visualizer, "chart_suggestions")
    builder.add_node(coordinator, "report")
    builder.add_edge("analysis_results", "chart_suggestions")
    builder.add_edge("chart_suggestions", "report")
    # The report also needs the analysis itself, but not before the charts are ready.
    builder.add_edge("analysis_results", "report", condition=wait_for("chart_suggestions"))
    builder.set_execution_timeout(600)
    return builder.build()


agent = strands_agent(build_graph, name="strands_report_coordinator")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Create a report on the sales_q4 dataset with visualization recommendations.",
        ).print_result()
