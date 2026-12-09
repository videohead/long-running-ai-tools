# LiteLLM - Agent & Stack Instructions

> **Quick Reference**: This is an alias/shortcut to the full documentation.
> 
> **Full documentation**: [.github/instructions/instructions.md](.github/instructions/instructions.md)

## TL;DR - Critical Rule

**🚨 LiteLLM MUST ONLY run in Docker.** No host processes allowed.

```bash
# Verify it's Docker-only
docker ps | grep litellm           # Should show container
ps aux | grep litellm | grep -v grep  # Should show NOTHING

# If host process exists (e.g., PID 895005):
sudo kill <PID>
bash /opt/core-services/scripts/stack restart
```

## What is LiteLLM?

LiteLLM is the **LLM abstraction layer** that:
- Routes requests from the chatbot to various LLM providers
- Manages model availability and failover
- Tracks token usage and costs
- Handles authentication and rate limiting
- Provides a unified OpenAI-compatible API

**Location**: `/opt/core-services/litellm`  
**Docker Container**: `litellm-litellm-1` (port 4200)  
**Database**: `litellm-db-1` (PostgreSQL, port 5433)

## In the Stack Architecture

```
Chatbot (port 3000)
    ↓ HTTP/REST
LiteLLM Proxy (Docker, port 4200)  ← YOU ARE HERE
    ↓ Routes to
├─ OpenAI API
├─ NVIDIA NIM
├─ vLLM local
└─ Ollama local
```

## Managing LiteLLM

### View Logs
```bash
docker logs litellm-litellm-1 -f
```

### Restart
```bash
cd /opt/core-services/litellm && docker compose restart litellm
# or
bash /opt/core-services/scripts/stack restart
```

### Check Health
```bash
# Health endpoint
curl http://127.0.0.1:4200/health/liveliness

# Models list (requires auth)
docker exec litellm-litellm-1 python3 -c "
import requests
h = {'Authorization': 'Bearer 95cd45580b307f3686df6a125085cb5568e2b74f1640ce76'}
r = requests.get('http://localhost:4000/v1/models', headers=h)
print(r.json())
"
```

## Configuration

**Models** are stored in PostgreSQL and configured via:
1. `config.yaml` (static configuration)
2. Admin API (`POST /admin/models`)
3. Direct database access

**Provider keys** are loaded from `/opt/provider-keys`:
- `api.key` → NVIDIA Inference API key
- `hub.key` → NVIDIA NGC Hub key

## Important Files

| File | Purpose |
|------|---------|
| `.github/instructions/instructions.md` | **Full documentation** ← Start here |
| `docker-compose.yml` | Docker configuration |
| `config.yaml` | Model routing configuration |
| `entrypoint.sh` | Container startup script |
| `.env` | Environment variables |

## Common Issues

**"Connection refused on port 11434"**
- Trying to connect to Ollama that isn't running
- Check if model backends are configured

**"No api key passed in"**
- Authentication is required for `/v1/models` and other endpoints
- Use master key in Authorization header

**Models not loading**
- Check `LiteLLM_ProxyModelTable` in PostgreSQL
- Verify config.yaml syntax
- Check Docker logs: `docker logs litellm-litellm-1`

## See Also

- **Full Stack**: `bash /opt/core-services/scripts/stack`
- **Chatbot**: `/opt/core-services/chatbot/DEPLOYMENT.md`
- **Agent Framework**: `/opt/core-services/agent-framework-service`
- **LiteLLM Docs**: https://docs.litellm.ai

---

**Next Step**: Read [.github/instructions/instructions.md](.github/instructions/instructions.md) for complete setup and troubleshooting.
