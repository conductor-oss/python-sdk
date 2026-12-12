# Deploy and serve

`serve.py` deploys a translated agent and keeps its tool workers running. `run_by_name.py`
then starts runs by the agent's name, from any process.

```shell
python serve.py          # terminal 1
python run_by_name.py    # terminal 2
```

A passthrough agent works the same way: serve `strands_agent(build_agent, name=...)`.
