# Quick Start for AI Agents & Operators

## ⚠️ Docker-Only Rule

**This service MUST run exclusively in Docker.** See the deployment guide below.

## Full Documentation

For comprehensive deployment, configuration, and troubleshooting instructions, see:

**[→ `.github/instructions/instructions.md`](.github/instructions/instructions.md)**

## Common Commands

### Start this service
```bash
cd $(dirname "$0")
docker-compose up -d
```

### View logs
```bash
cd $(dirname "$0")
docker-compose logs -f
```

### Stop this service
```bash
cd $(dirname "$0")
docker-compose down
```

### Check health
```bash
docker ps --filter "name=$(basename $(dirname "$0"))"
```

---

**For the full stack**, use the main startup script:
```bash
bash /opt/core-services/scripts/stack start
```

**See:** [→ Full deployment guide](.github/instructions/instructions.md)
