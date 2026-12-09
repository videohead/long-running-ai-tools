# ⚠️ Docker-Only Deployment

**This service MUST run exclusively in Docker.** Do not attempt to run it on the host machine.

## Why Docker-Only?

- **Isolation**: Dependencies and configuration are contained and won't conflict with the host
- **Resource Management**: CPU, memory, and GPU resources are properly allocated and limited
- **Port Management**: All ports are mapped consistently through Docker networking
- **Easy Restart**: Clean stop/start cycles through Docker Compose
- **Consistency**: Ensures the entire stack behaves identically across environments

## Startup

**Use the main stack script (recommended):**
```bash
bash /opt/core-services/scripts/stack start
```

**Or start this service's Docker Compose directly:**
```bash
cd /opt/PROJECT_NAME
docker-compose up -d
docker-compose logs -f
```

## Shutdown

**Via main stack script:**
```bash
bash /opt/core-services/scripts/stack stop
```

**Or stop this service's Docker Compose:**
```bash
cd /opt/PROJECT_NAME
docker-compose down
```

## Documentation

For comprehensive deployment and configuration details, see:
- [`/opt/core-services/litellm/AGENTS.md`](../litellm/AGENTS.md) - Quick reference for Docker-only requirement
- [`/opt/core-services/litellm/.github/instructions/instructions.md`](../litellm/.github/instructions/instructions.md) - Full deployment guide

---

# *🚅 litellm*

> ⚠️ **DEPLOYMENT NOTE**: This LiteLLM deployment **MUST ONLY run in Docker**. See [AGENTS.md](AGENTS.md) for deployment instructions and stack architecture.

[![PyPI Version](https://img.shields.io/pypi/v/litellm.svg)](https://pypi.org/project/litellm/)
[![PyPI Version](https://img.shields.io/badge/stable%20version-v0.1.1-blue?color=green&link=https://pypi.org/project/litellm/0.1.1/)](https://pypi.org/project/litellm/0.1.1/)
[![CircleCI](https://dl.circleci.com/status-badge/img/gh/BerriAI/litellm/tree/main.svg?style=svg)](https://dl.circleci.com/status-badge/redirect/gh/BerriAI/litellm/tree/main)
[![ New Relea Tests](https://github.com/BerriAI/litellm/actions/workflows/tests.yml/badge.svg)](https://github.com/BerriAI/litellm/actions/workflows/tests.yml)
[![Publish to PyPI](https://github.com/BerriAI/litellm/actions/workflows/publish_pypi.yml/badge.svg?branch=main)](https://github.com/BerriAI/litellm/actions/workflows/publish_pypi.yml) ![Downloads](https://img.shields.io/pypi/dm/litellm)

[![](https://dcbadge.vercel.app/api/server/wuPM9dRgDw)](https://discord.gg/wuPM9dRgDw)

a simple & light 100 line package to call OpenAI, Azure, Cohere, Anthropic API Endpoints 

litellm manages:
- translating inputs to completion and embedding endpoints
- guarantees consistent output, text responses will always be available at `['choices'][0]['message']['content']`

# usage

Read the docs - https://litellm.readthedocs.io/en/latest/

## quick start
```
pip install litellm
```

```python
from litellm import completion

## set ENV variables
# ENV variables can be set in .env file, too. Example in .env.example
os.environ["OPENAI_API_KEY"] = "openai key"
os.environ["COHERE_API_KEY"] = "cohere key"

messages = [{ "content": "Hello, how are you?","role": "user"}]

# openai call
response = completion(model="gpt-3.5-turbo", messages=messages)

# cohere call
response = completion("command-nightly", messages)

# azure openai call
response = completion("chatgpt-test", messages, azure=True)

# openrouter call
response = completion("google/palm-2-codechat-bison", messages)
```
Code Sample: [Getting Started Notebook](https://colab.research.google.com/drive/1gR3pY-JzDZahzpVdbGBtrNGDBmzUNJaJ?usp=sharing)

Stable version
```
pip install litellm==0.1.1
```

# hosted version
- [Grab time if you want access 👋](https://calendly.com/d/4mp-gd3-k5k/berriai-1-1-onboarding-litellm-hosted-version)

# why did I build this 
- **Need for simplicity**: My code started to get extremely complicated managing & translating calls between Azure, OpenAI, Cohere

# Support
Contact us at ishaan@berri.ai / krrish@berri.ai
