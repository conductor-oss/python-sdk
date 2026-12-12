# Model providers

One agent per Strands model class: Bedrock, Anthropic, OpenAI, LiteLLM and Ollama. **Runs as:**
translated. The script prints the model settings Conductor receives, then runs the agent.

```shell
python model_providers.py            # bedrock
python model_providers.py litellm
```

The server makes the model calls with its own provider configuration, including the Bedrock
region and Ollama host. A custom endpoint (for example `client_args={"base_url": ...}`) or a
setting other than `temperature` and `max_tokens` can't be translated.
