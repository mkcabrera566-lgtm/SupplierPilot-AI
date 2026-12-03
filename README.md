# SupplierPilot AI — Enterprise Audit Intelligence Platform

**SupplierPilot AI** is an enterprise-grade audit intelligence platform designed for supplier compliance auditing, document evidence extraction, discrepancy detection, risk scoring, and human-in-the-loop (HITL) audit approval workflows.

## Frozen Deployment Architecture

- **Single Codebase, Unified Business Logic, Configurable Deployment Modes**
- Supports:
  1. **Local Development** (Docker Compose + hot-reload backend/frontend)
  2. **Cloud SaaS** (Multi-tenant managed cloud deployment with strict tenant isolation)
  3. **Enterprise Private / On-Premise Deployment** (Single-tenant or multi-org isolated Docker/Kubernetes deployment, air-gap/private-LLM compatible)

## Project Governance

- **Gemini (Project Commander)**: Architecture direction, research facilitation, ADR ownership, task assignment, integration.
- **Codex (Technical Implementation Lead)**: Independent architectural review, risk identification, implementation, testing, Docker deployment.
- **GPT (Product Architect & Quality Reviewer)**: Product scope, quality review, milestone acceptance.
- **Project Owner**: Final product & major risk authority.

## Documentation Index

- [Environment Report](docs/ENVIRONMENT_REPORT.md)
- [Product Requirements Document (PRD)](docs/PRD.md)
- [Architecture Specification](docs/ARCHITECTURE.md)
- [Database Design](docs/DATABASE.md)
- [API Specification](docs/API_SPEC.md)
- [Development Plan](docs/DEVELOPMENT_PLAN.md)
- [Architecture Decision Records (ADR-001 ~ ADR-012)](docs/adr/README.md)

## Quick Start (Local Development)

```bash
cp .env.example .env
# Start infrastructure services (PostgreSQL + pgvector, Redis, MinIO optional profile)
docker compose up -d
```

See [docs/DEVELOPMENT_PLAN.md](docs/DEVELOPMENT_PLAN.md) and [docs/ENVIRONMENT_REPORT.md](docs/ENVIRONMENT_REPORT.md) for full setup and verification instructions.
