"""ML Engineering Pipeline — sequential, parallel and loop phases together.

Mirrors the machine-learning-engineering (MLE-STAR) ADK sample.

    data_analyst
      -> exploration (linear, tree and neural network modelers in parallel)
      -> evaluator
      -> refinement (optimizer and validator, two rounds)
      -> reporter

Each phase sees the output of every earlier phase.

Runs as: passthrough.
"""

from strands import Agent
from strands.multiagent import GraphBuilder

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_graph import wait_for
from example_model import make_model


REFINEMENT_ROUNDS = 2


def fewer_than(limit, node_id):
    """An edge condition that holds until ``node_id`` has run ``limit`` times."""

    def condition(state) -> bool:
        return sum(node.node_id == node_id for node in state.execution_order) < limit

    return condition


def build_exploration():
    linear_modeler = Agent(
        name="linear_modeler",
        model=make_model(),
        system_prompt=(
            "You are a machine learning engineer specializing in linear models. "
            "Based on the data analysis in the conversation, propose a linear modeling approach:\n"
            "- Model choice (e.g., Ridge, Lasso, ElasticNet, Logistic Regression)\n"
            "- Feature engineering strategy\n"
            "- Expected strengths and weaknesses\n"
            "- Estimated performance range\n"
            "Keep it to 4-5 bullet points."
        ),
    )
    tree_modeler = Agent(
        name="tree_modeler",
        model=make_model(),
        system_prompt=(
            "You are a machine learning engineer specializing in tree-based models. "
            "Based on the data analysis in the conversation, propose a tree-based approach:\n"
            "- Model choice (e.g., Random Forest, XGBoost, LightGBM, CatBoost)\n"
            "- Feature engineering strategy\n"
            "- Key hyperparameters to tune\n"
            "- Expected strengths and weaknesses\n"
            "Keep it to 4-5 bullet points."
        ),
    )
    nn_modeler = Agent(
        name="nn_modeler",
        model=make_model(),
        system_prompt=(
            "You are a machine learning engineer specializing in neural networks. "
            "Based on the data analysis in the conversation, propose a neural network approach:\n"
            "- Architecture choice (e.g., MLP, TabNet, FT-Transformer)\n"
            "- Input preprocessing and embedding strategy\n"
            "- Training considerations (learning rate, batch size, regularization)\n"
            "- Expected strengths and weaknesses\n"
            "Keep it to 4-5 bullet points."
        ),
    )

    builder = GraphBuilder()
    builder.add_node(linear_modeler, "linear_modeler")
    builder.add_node(tree_modeler, "tree_modeler")
    builder.add_node(nn_modeler, "nn_modeler")
    builder.set_execution_timeout(600)
    return builder.build()


def build_refinement():
    optimizer = Agent(
        name="optimizer",
        model=make_model(),
        system_prompt=(
            "You are a hyperparameter optimization specialist. Based on the selected "
            "model and any previous optimization feedback in the conversation:\n"
            "1. Suggest specific hyperparameter values to try\n"
            "2. Explain the rationale (e.g., reduce overfitting, increase capacity)\n"
            "3. Predict the expected improvement\n\n"
            "If this is a subsequent iteration, refine based on the validator's feedback."
        ),
    )
    validator = Agent(
        name="validator",
        model=make_model(),
        system_prompt=(
            "You are a model validation expert. Review the optimizer's suggestions:\n"
            "1. Are the hyperparameter choices reasonable?\n"
            "2. Is there risk of overfitting or underfitting?\n"
            "3. Suggest one additional tweak that could help\n\n"
            "Provide brief, actionable feedback."
        ),
    )

    builder = GraphBuilder()
    builder.add_node(optimizer, "optimizer")
    builder.add_node(validator, "validator")
    builder.add_edge("optimizer", "validator")
    builder.add_edge("validator", "optimizer", condition=fewer_than(REFINEMENT_ROUNDS, "validator"))
    builder.set_entry_point("optimizer")
    builder.set_max_node_executions(2 * REFINEMENT_ROUNDS)
    builder.set_execution_timeout(600)
    return builder.build()


def build_graph():
    data_analyst = Agent(
        name="data_analyst",
        model=make_model(),
        system_prompt=(
            "You are a data scientist performing exploratory data analysis. "
            "Given a dataset description, analyze it and provide:\n"
            "1. Key features and their likely importance\n"
            "2. Data quality considerations (missing values, outliers, scaling)\n"
            "3. Recommended preprocessing steps\n"
            "4. Which model families are most promising and why\n\n"
            "Be concise and structured. Output a numbered analysis."
        ),
    )
    evaluator = Agent(
        name="evaluator",
        model=make_model(),
        system_prompt=(
            "You are a senior ML engineer evaluating model proposals. "
            "Review the three modeling approaches (linear, tree-based, neural network) "
            "from the conversation and:\n"
            "1. Compare their expected performance on this specific dataset\n"
            "2. Consider training cost, interpretability, and maintenance\n"
            "3. Select the BEST approach with a clear justification\n"
            "4. Identify the top 3 hyperparameters to tune for the selected model\n\n"
            "Output your selection clearly as: 'Selected model: [name]' followed by reasoning."
        ),
    )
    reporter = Agent(
        name="reporter",
        model=make_model(),
        system_prompt=(
            "You are a technical writer producing an ML project summary. "
            "Based on the entire conversation (data analysis, model exploration, "
            "evaluation, and refinement), write a concise final report:\n\n"
            "## ML Pipeline Report\n"
            "- **Dataset**: Brief description\n"
            "- **Selected Model**: Name and rationale\n"
            "- **Key Hyperparameters**: Final recommended values\n"
            "- **Expected Performance**: Estimated metrics\n"
            "- **Next Steps**: 2-3 recommendations for production deployment\n\n"
            "Keep the report under 200 words."
        ),
    )

    phases = {
        "data_analyst": data_analyst,
        "exploration": build_exploration(),
        "evaluator": evaluator,
        "refinement": build_refinement(),
        "reporter": reporter,
    }
    stages = list(phases)
    builder = GraphBuilder()
    for phase, executor in phases.items():
        builder.add_node(executor, phase)
    # Give each phase the output of every earlier phase, once the one before it is done.
    for i, stage in enumerate(stages):
        for earlier in stages[:i]:
            builder.add_edge(earlier, stage, condition=wait_for(stages[i - 1]))
    builder.set_execution_timeout(600)
    return builder.build()


agent = strands_agent(build_graph, name="strands_ml_pipeline")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "Build a model to predict California housing prices. The dataset has 20,640 samples "
            "with 8 features: MedInc, HouseAge, AveRooms, AveBedrms, Population, AveOccup, "
            "Latitude, Longitude. Target: MedianHouseValue (continuous, in $100k units). "
            "Metric: RMSE. Some features have skewed distributions.",
        ).print_result()
