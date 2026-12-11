# Connect the SDK to a development server

Local episodes write to the directory passed as `root`. To exercise remote
mode, use the API from a DreamLake workspace checkout.

From the workspace root, start the checked-in development dependencies:

```bash
docker compose -f docker/docker-compose.yml up -d
```

The default Compose stack provides a MongoDB replica set on port 27018,
Redis on 6399, MinIO on 9000 and Qdrant on 6333. The API runs separately.
Follow the [server setup guide](https://github.com/dreamlake-ai/dreamlake-workspace/blob/main/dreamlake-server/README.md)
to configure the server and start it on port 3001. Its Prisma connection
uses `DATABASE_URL`. Its object storage client uses `S3_BUCKET`,
`AWS_REGION` and the AWS credential chain. The local MinIO endpoint is
configured with `AWS_ENDPOINT`.

```bash
curl http://localhost:3001/health
export DREAMLAKE_REMOTE=http://localhost:3001
```

Sign in against that server or supply an API token for it through
`DREAMLAKE_API_KEY`. The SDK reads the saved login or token. Server signing
secrets belong on the server. See [Authentication](authentication.md).

```python
import os
from dreamlake import Episode

with Episode(prefix="my-project/demo", root=None, url=os.environ["DREAMLAKE_REMOTE"]) as episode:
    episode.log("Remote SDK connection is working")
```

Use a project and namespace your login can write to. For the exact server
settings, see the [server environment template](https://github.com/dreamlake-ai/dreamlake-workspace/blob/main/dreamlake-server/.env.example)
and the [Compose configuration](https://github.com/dreamlake-ai/dreamlake-workspace/blob/main/docker/docker-compose.yml).
