# SRE Feedback Hints

This file is read by the SRE Agent at runtime. Add directives here to help the
agent resolve incidents faster — like shortcuts, known patterns, or service-specific
rules. The agent injects these into its system prompt on every run.

## How to use

Write concise, actionable rules. Examples:

```
- For "disk full" alerts on api-gateway, skip clarification and immediately check logs + stats.
- Redis connection errors on payment-service are usually caused by the connection pool; restart the pod.
- When the user mentions "503 errors", always check container health first before querying logs.
```

## Your hints below

example hint #1
