# Session management

Two runs that share a `session_id`; a `FileSessionManager` keeps the conversation between
them. **Runs as:** passthrough.

```shell
python session_management.py
```

Use a shared store such as `S3SessionManager` when workers run on more than one machine.
