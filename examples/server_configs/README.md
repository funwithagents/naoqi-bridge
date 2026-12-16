# Server configs

A server config wraps a bridge config, a `bridge` block, with that server's own settings, a `server` block ([docs/reference/configuration.md](../../docs/reference/configuration.md)). The two here run the simulated Nao of [../configs/sim-nao.json](../configs/sim-nao.json):

| File | Server | Streams |
|---|---|---|
| [mcp-sim.json](mcp-sim.json) | `naoqi-mcp-server`, over stdio | none: an agent's tools need no stream |
| [websocket-sim.json](websocket-sim.json) | `naoqi-websocket-server`, on port 8002 | joints, audio, top camera |

```bash
uv run naoqi-mcp-server --config examples/server_configs/mcp-sim.json
uv run naoqi-websocket-server --config examples/server_configs/websocket-sim.json
```

They need what `sim-nao.json` needs: the `naoqi-bridge[sim]` extra, Docker and the 2.1 images built once.

**Another robot:** replace the `bridge` block with any profile of [../configs/](../configs/), pasted as it is. For your Nao, the content of `real.json` with its address in `robot.ip`:

```json
{
  "bridge": { "backend": "real", "robot": { "ip": "192.168.1.42" } },
  "server": { "transport": "stdio" }
}
```
