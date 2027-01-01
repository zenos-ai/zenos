"""Host-local technology vocabulary. Only distinctive names imply an area."""
import json
import os
import re
from pathlib import Path

GROUPS = {
    "database/orm": "SQLite PostgreSQL MySQL DuckDB SQLAlchemy MariaDB CockroachDB SQLModel JDBC HibernateORM",
    "nosql/document stores": "MongoDB CouchDB DynamoDB CassandraDB",
    "caching": "Memcached",
    "graphql": "GraphQL",
    "rpc/grpc": "gRPC",
    "containers": "Docker Podman containerd",
    "kubernetes/orchestration": "Kubernetes K8s OpenShift",
    "ml/models": "PyTorch TensorFlow Scikit-learn XGBoost LightGBM Keras",
    "testing/fixtures": "pytest JUnit PHPUnit RSpec TestNG Vitest PlaywrightTest",
    "web framework": "Django FastAPI FlaskAPI Rails ASP.NET Express.js NestJS SpringBoot",
    "frontend/components": "ReactJS Vue.js AngularJS SvelteKit Next.js",
    "queues/messaging": "RabbitMQ ActiveMQ NATS.io",
    "streaming/events": "Kafka Flink",
    "observability/monitoring": "OpenTelemetry Grafana Datadog Prometheus.io",
    "infrastructure as code": "Terraform Pulumi Ansible",
    "ci/cd": "Jenkins CircleCI Buildkite",
    "dataframes/tabular data": "PyArrow Modin",
    "vector search/embeddings": "Milvus Qdrant pgvector FAISS",
    "search/indexing": "Elasticsearch OpenSearch Solr",
    "graph databases": "Neo4j ArangoDB",
    "logging": "Log4j Logback",
    "encoding/serialization": "Protobuf MessagePack",
    "validation/schemas": "Pydantic",
    "auth/security": "OAuth2 OpenID",
    "": "NumPy Python Java JavaScript TypeScript Golang Rust Ruby PHP Kotlin Scala C++ C# .NET Node.js Redis",
}


class ConfigurationError(ValueError):
    pass


def detect(text, known):
    names = {name.casefold(): (name, area) for area, group in GROUPS.items() for name in group.split()}
    path = os.environ.get("ZENOS_RESEARCH_TECHNOLOGIES")
    if path:
        try:
            config = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigurationError("Cannot read research technology JSON") from exc
        if not isinstance(config, dict):
            raise ConfigurationError("Expected a technology to area mapping")
        for name, area in config.items():
            if not re.fullmatch(r"[\w.+#-][\w .+#/-]{0,63}", name) or name != name.strip():
                raise ConfigurationError("Invalid technology name")
            if area is None:
                names.pop(name.casefold(), None)
            elif isinstance(area, str) and (not area or area in known):
                names[name.casefold()] = (name, area)
            else:
                raise ConfigurationError(f"Unknown area for {name}")
    hits = [(name, area) for name, area in names.values()
            if re.search(r"(?<![\w+#])" + re.escape(name) + r"(?![\w+#])", text, re.I)]
    return [name for name, _ in hits], list(dict.fromkeys(a for _, a in hits if a and a in known))
