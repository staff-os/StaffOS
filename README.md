# StaffOS

[中文说明](README.zh-CN.md) · [Documentation](docs/README.md) · [Releases](https://github.com/staff-os/StaffOS/releases)

StaffOS is a web workbench for managing AI agents. Configure agent instances, inspect their status and logs, and route model requests through a shared proxy. The repository provides the workbench, management API and model proxy. You supply the agent runtime image.

## Start with Docker Compose

Use a host capable of running Linux/AMD64 containers. The stack has five services: `workbench` (web UI), `staffos-backend` (management API), `postgres` (state), `llm-proxy` (model requests) and `shared-host` (agent runtime).

1. Copy `.env.example` to `.env`. Set `POSTGRES_PASSWORD` and update the password in `DATABASE_URL` to match. Set independent `JWT_SECRET`, `ENCRYPTION_KEY` and `LLM_PROXY_PLATFORM_KEY` values. Compose supplies the same platform key to the backend and proxy. Never commit `.env`.
2. Set `SHARED_HOST_IMAGE` to a compatible runtime image available locally or in a registry you can access. The sample name does not guarantee a public image. See [image and storage setup](docs/guides/public-setup.md).
3. From the repository root, validate the configuration and start the stack:

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

Open `http://localhost` or the port configured in `PORTAL_PORT`. If the page loads but an agent cannot respond, check `docker compose logs --tail=100 shared-host llm-proxy`. A working UI does not establish model access.

## Before deployment

- The backend mounts the host Docker socket. Use a trusted host and restrict access to the management API and published ports.
- PostgreSQL, instance files and proxy CLI state use bind mounts under `volumes/` by default. Back up the actual mount sources before upgrading.
- This release targets fresh installations. Older service names, storage paths, API keys and environment settings are not migrated automatically.

[Contributing](CONTRIBUTING.md) · [Upstream notices](docs/upstream-notices.md)
