# Long Running AI Tools

## Project Summary and Marketing Strategy

**Recommended positioning:** A self-hosted AI work execution platform, not simply another chatbot or agent framework.

The central distinction is between *having a conversation with AI* and *delegating meaningful work to AI systems that can continue operating beyond the conversation*.

**Tagline:** Start with a conversation. Finish with completed work.

**Repository:** https://github.com/videohead/long-running-ai-tools

> **Evidence note:** The architecture and service responsibilities below are based on the repository README reviewed December 2026. Descriptions of applications and marketing promises should be validated with demonstrations before being represented as proven outcomes.

## 1. Core Marketing Story

Most AI assistants are designed around individual interactions. You ask a question, receive an answer, and continue the conversation.

But real development and project work doesn't happen in a single exchange. It involves planning, research, writing code, running tests, reviewing results, correcting failures, and coordinating multiple steps over time.

Long Running AI Tools explores a different approach. Instead of treating AI as a conversational endpoint, it uses conversation as the starting point for structured, persistent work.

Users can initiate tasks through a chat interface, delegate execution to specialized AI services, and use durable workflows to manage work that extends beyond a single interaction.

The platform brings together agent orchestration, workflow execution, model routing, development tools, and task management in a self-hosted environment.

**The goal: Make AI useful for work that takes longer than a chat session.**

## 2. What the Project Does

The repository describes independently deployable Docker services operating together on one host.

| Capability | Technology | Responsibility |
|---|---|---|
| Conversational interface | Next.js chatbot | Authenticated chat, application tools, MAF delegation |
| Agent orchestration | Microsoft Agent Framework | Planning, generation, evaluation, durable tasks, sessions, memory APIs |
| Durable execution | Hatchet | Workflow execution and task workers |
| Stateful workflows | LangGraph | Workflow checkpoints |
| Model routing | LiteLLM | Model routing, usage, and spend accounting |
| Host tool integration | Ubuntu MCP server | Policy-controlled filesystem, commands, and Docker operations |
| Browser automation | Browser MCP | Stateful browser automation |
| Task management | Task Gateway | Authenticated task access and typed workflows |
| Human file access | Filebrowser | File management |
| Testing | Test utilities | Service-pinned unit and integration test runners |

### The architectural distinction

Many AI projects focus on improving model responses. This project addresses another problem: **How do you turn AI-generated intentions into manageable, executable work?**

That requires:

1. **Task interpretation:** Understand the desired outcome.
2. **Planning:** Break complex requests into manageable operations.
3. **Execution:** Run tools and workflows.
4. **Persistence:** Maintain state through extended operations.
5. **Evaluation:** Assess results and determine next steps.
6. **Observability:** Make execution inspectable.
7. **Human control:** Let people direct and review work.

These are architectural goals and capabilities, not blanket claims that every workflow has been validated.

## 3. The Problems Being Solved

### AI conversations are not completed work

An assistant can explain how to build an application, but actual implementation can require many operations across tools, environments, and sessions.

**Approach:** Use conversation to initiate structured workflows that can execute without a continuous chat exchange.

### Complex AI tasks need durable execution

Long-running work can encounter interruptions, execution failures, and lost context.

**Approach:** Combine orchestration, persistent task execution, and checkpoints.

### AI tools are fragmented

Developers use different models, agent frameworks, MCP servers, and automation systems. Integrating them can become a project of its own.

**Approach:** Coordinate these components in a self-hosted architecture while preserving their distinct responsibilities.

## 4. Strongest Differentiator

> **AI agents that work beyond the conversation.**

The central value is the connection between conversational initiation and durable execution, rather than simply the number of agents or frameworks involved.

**Traditional interaction:** Ask → Response → Ask again → Response.

**Long Running AI Tools:** Describe objective → Plan → Delegate → Execute → Evaluate → Continue or complete.

Microsoft Agent Framework, LangGraph, and Hatchet serve complementary roles instead of being presented as interchangeable solutions.

## 5. Marketing Copy Options

### Option A: Developer-focused

#### AI development doesn't have to stop when the conversation ends.

Long Running AI Tools is an open-source, self-hosted architecture for executing complex AI development workflows.

Built around Microsoft Agent Framework, LangGraph, Hatchet, LiteLLM, and MCP, it connects conversational AI interfaces to durable task execution, agent coordination, and development tools.

Initiate work through chat, coordinate specialized agents, execute multi-step workflows, and manage tasks that extend beyond individual interactions.

**From AI conversations to AI-powered execution.**

### Option B: Product-focused

#### Give AI a job, not just a prompt.

AI assistants are excellent at answering questions. Real projects demand more.

Long Running AI Tools connects the simplicity of conversational AI with the infrastructure needed to execute complex work.

Describe what you want to accomplish, then use coordinated agents, persistent workflows, and integrated development tools to carry out the work.

It's a practical foundation for moving from AI assistance toward AI-enabled project execution.

**Start the conversation. Keep the work moving.**

### Option C: Open-source and technical-community focused

#### Building the infrastructure for long-running AI work.

What happens when an AI task takes hours instead of seconds?

What happens when it requires multiple agents, persistent state, tool execution, and recovery from failure?

Long Running AI Tools is an open-source project exploring those questions through a self-hosted architecture.

It brings together established agent frameworks, workflow engines, model gateways, and MCP integrations to support AI tasks that operate beyond the traditional request-response cycle.

The project emphasizes practical integration, inspectable execution, and developer control.

**An experimental platform for AI systems that do real work.**

## 6. Recommended Website Structure

### Hero

**AI that works beyond the conversation.**

Start complex development and project tasks through chat. Coordinate agents, execute persistent workflows, and connect AI to the tools needed to get work done.

- **Primary CTA:** Explore on GitHub
- **Secondary CTA:** Understand the Architecture

### The Challenge

**Real work takes more than one prompt.**

Explain why conventional chat interactions struggle with extended workflows.

### How It Works

**From conversation to execution.**

Explain the flow in terms of user outcomes rather than framework names.

### Core Capabilities

- Long-running task execution
- Multi-agent orchestration
- Persistent workflow state
- Flexible model routing
- MCP-powered development tools
- Self-hosted infrastructure
- Execution monitoring and evaluation

### Practical Applications

These are intended scenarios; label individual demonstrations with their actual validation status.

- **Software development:** Plan implementation, modify code, execute tests, evaluate results.
- **Research and documentation:** Coordinate multi-step gathering and document production.
- **Project maintenance:** Run structured tasks involving files, services, and development environments.
- **Browser workflows:** Combine browser automation with AI-driven task execution.

### Open Source

**Build on infrastructure you control.**

Highlight Docker-based deployment, model flexibility, modular services, and inspectable workflows.

## 7. Evidence and Demonstration Strategy

The repository history references a multi-hour, multi-loop harness execution. This is a promising basis for a documented case study, but a commit message alone should not be treated as a complete performance benchmark.

| Demonstration | What it should establish |
|---|---|
| Multi-hour development task | Work continues beyond a short interaction |
| Interrupted workflow recovery | Execution state survives interruption |
| Multi-agent development cycle | Planning, implementation, testing, and evaluation can be coordinated |

For each demonstration, record:

1. Original user request
2. Execution workflow
3. Agents and tools involved
4. Total execution time
5. Number of workflow steps
6. Failures and recovery behavior
7. Deliverables produced
8. Human intervention required

Use these results to substantiate claims and identify limitations.

## 8. Positioning Guidance

Avoid leading with descriptions such as:

- Another AI chatbot
- A replacement for GitHub Copilot
- A general-purpose autonomous AI system
- A new agent framework
- A collection of Docker services

These either undersell the project or imply unverified capabilities.

Instead, emphasize three pillars:

1. **Conversational initiation**
2. **Durable execution**
3. **Developer control**

### Recommended final positioning

# Long Running AI Tools

**AI that works beyond the conversation.**

An open-source, self-hosted platform for initiating, coordinating, and managing long-running AI development and project workflows.

Built for developers who want to move beyond one-off AI interactions toward persistent, tool-connected execution.

[Explore the project on GitHub](https://github.com/videohead/long-running-ai-tools)

## 9. Strategic Narrative

Position the project as a practical investigation into **what is required to make agentic AI operationally useful**.

This is more credible than claiming to have completed a universal autonomous development product. It creates opportunities for technical articles, architecture walkthroughs, benchmark demonstrations, and real-world case studies.

**Recommended marketing mix:** Lead with Option B's accessible product message, support it with Option A's technical specificity, and use Option C's transparency to build trust with the open-source community.

The story should move from *the technologies integrated* to *the work those integrations make possible*.

## Sources

- [videohead/long-running-ai-tools GitHub repository](https://github.com/videohead/long-running-ai-tools), README and repository overview reviewed December 2026.
