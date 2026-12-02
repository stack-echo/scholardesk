.PHONY: dev redis up down lint test build proto

# 本地开发一条命令：Redis + 控制面 + 智能体面
dev: redis
	@echo "Redis 已起；另开两个终端跑：make server / make worker"

redis:
	docker compose up -d redis

server:
	cd control-plane && go build -o bin/control-plane ./cmd/control-plane && ./bin/control-plane -config ../config.yaml

worker:
	cd agent-plane && PYTHONPATH=gen uv run python worker.py

down:
	docker compose down

lint:
	cd control-plane && go vet ./...
	cd agent-plane && uv run ruff check .

test:
	cd control-plane && go test ./...
	cd agent-plane && uv run pytest

build:
	cd control-plane && go build ./...

# proto 契约：lint + 编译 + 两侧代码生成（改动后必须重跑并同 PR 提交）
proto:
	cd proto && buf lint && buf generate
