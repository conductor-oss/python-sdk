"""Financial Advisor — a coordinator that consults specialist agents.

Mirrors the financial-advisor ADK sample. The advisor calls each specialist with
Agent.as_tool() and writes the recommendation itself.

Runs as: passthrough.
"""

from strands import Agent, tool

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


@tool
def get_portfolio(client_id: str) -> dict:
    """Get the investment portfolio for a client."""
    portfolios = {
        "CLT-001": {
            "client": "Sarah Chen",
            "total_value": 250000,
            "holdings": [
                {"asset": "AAPL", "shares": 100, "value": 17500},
                {"asset": "GOOGL", "shares": 50, "value": 8750},
                {"asset": "US Treasury Bonds", "units": 200, "value": 200000},
                {"asset": "S&P 500 ETF", "shares": 150, "value": 23750},
            ],
            "risk_profile": "moderate",
        },
    }
    return portfolios.get(client_id.upper(), {"error": f"Client {client_id} not found"})


@tool
def calculate_returns(asset: str, period_months: int = 12) -> dict:
    """Calculate returns for an asset over a period."""
    returns = {
        "AAPL": {"return_pct": 15.2, "annualized": 15.2},
        "GOOGL": {"return_pct": 22.1, "annualized": 22.1},
        "US Treasury Bonds": {"return_pct": 4.5, "annualized": 4.5},
        "S&P 500 ETF": {"return_pct": 12.8, "annualized": 12.8},
    }
    data = returns.get(asset, {"return_pct": 0, "annualized": 0})
    return {"asset": asset, "period_months": period_months, **data}


@tool
def get_market_data(sector: str) -> dict:
    """Get current market data for a sector."""
    sectors = {
        "technology": {"trend": "bullish", "pe_ratio": 28.5, "ytd_return": "18.3%"},
        "healthcare": {"trend": "neutral", "pe_ratio": 22.1, "ytd_return": "8.7%"},
        "energy": {"trend": "bearish", "pe_ratio": 15.3, "ytd_return": "-2.1%"},
        "bonds": {"trend": "stable", "yield": "4.5%", "ytd_return": "3.2%"},
    }
    return sectors.get(sector.lower(), {"error": f"Sector '{sector}' not found"})


@tool
def get_economic_indicators() -> dict:
    """Get current key economic indicators."""
    return {
        "gdp_growth": "2.1%",
        "inflation": "3.2%",
        "unemployment": "3.8%",
        "fed_rate": "5.25%",
        "consumer_confidence": 102.5,
    }


@tool
def estimate_tax_impact(gains: float, holding_period_months: int) -> dict:
    """Estimate tax impact of selling an investment."""
    if holding_period_months >= 12:
        rate = 0.15  # Long-term capital gains
        category = "long-term"
    else:
        rate = 0.32  # Short-term (ordinary income)
        category = "short-term"
    tax = round(gains * rate, 2)
    return {
        "gains": gains,
        "holding_period": f"{holding_period_months} months",
        "category": category,
        "tax_rate": f"{rate*100}%",
        "estimated_tax": tax,
    }


def build_agent():
    portfolio_analyst = Agent(
        name="portfolio_analyst",
        description="Analyzes client portfolios and calculates returns.",
        model=make_model(),
        system_prompt="You are a portfolio analyst. Use tools to retrieve and analyze client portfolios.",
        tools=[get_portfolio, calculate_returns],
        callback_handler=None,
    )
    market_researcher = Agent(
        name="market_researcher",
        description="Researches market conditions and economic indicators.",
        model=make_model(),
        system_prompt="You are a market researcher. Provide sector analysis and economic outlook.",
        tools=[get_market_data, get_economic_indicators],
        callback_handler=None,
    )
    tax_advisor = Agent(
        name="tax_advisor",
        description="Advises on tax implications of investment decisions.",
        model=make_model(),
        system_prompt="You are a tax advisor. Estimate tax impacts of proposed changes.",
        tools=[estimate_tax_impact],
        callback_handler=None,
    )
    return Agent(
        name="strands_financial_advisor",
        model=make_model(),
        system_prompt=(
            "You are a senior financial advisor. Help clients with investment advice. "
            "Use the portfolio analyst to review holdings, market researcher for conditions, "
            "and tax advisor for tax implications. Provide a comprehensive recommendation."
        ),
        tools=[portfolio_analyst.as_tool(), market_researcher.as_tool(), tax_advisor.as_tool()],
    )


agent = strands_agent(build_agent, name="strands_financial_advisor")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "I'm client CLT-001. Review my portfolio and tell me if I should rebalance "
            "given current market conditions. What would the tax impact be if I sold some AAPL?",
        ).print_result()
