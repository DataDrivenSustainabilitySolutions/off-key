# Sources

A source is an MQTT broker, an HTTP API or a push endpoint described in the catalogue so its readings can be previewed, recorded and monitored.

Pull sources (**MQTT broker** and **HTTP API**) are strictly read-only: Aberration subscribes to topics or sends `GET` requests and never writes back. Push sources (**Push HTTP / OTLP**) accept authenticated metric batches posted directly to the API.

## Add a source

On **Sources**, choose **Add → Broker** (requires **Manage sources**). A source's protocol is fixed once readings are added to it:

| Protocol | Connection settings | How telemetry arrives |
| --- | --- | --- |
| **MQTT broker** | Host, port, transport (`MQTT / TCP` or `MQTT / WebSocket` with path), TLS toggle and optional credential reference. | Aberration subscribes at QoS 1 to the topics of recorded readings. |
| **HTTP API** | Host, port, scheme (`HTTPS` or `HTTP`) and optional credential reference. | Aberration polls each recorded reading's request path on a schedule with `GET`. Readings sharing a path share one request. |
| **Push HTTP / OTLP** | Display name only; create scoped **Ingest tokens** on the source's **Recording** tab after saving. | External services push JSON or NDJSON batches to `POST /v1/ingest` or OTLP/HTTP JSON metrics (`gauge` and `sum`) to `POST /v1/ingest/otlp` using `Authorization: Bearer offkey_ingest_…`. |

Outbound MQTT hosts, HTTP origins and private SOCKS5 network routes are governed by operator configuration; see [Catalogue and collection](../operations/system-collection.md).

## Source credentials

Store upstream logins under **Settings → Catalogue → Source credentials** rather than embedding secrets in catalogue files:

- **MQTT:** username and password.
- **HTTP:** Bearer token, Basic authentication (username and password), or a custom header token (for example `X-API-Key`).

Credentials are AES-256-GCM envelope-encrypted in PostgreSQL (when `CREDENTIAL_ENCRYPTION_KEY` is configured), hot-reloaded by the collector within seconds of rotation, and never included in catalogue JSON exports. Reference a stored credential by name in the source's **Credential reference** field.

## Auto-discover readings

Instead of entering every topic and JSON field manually on an MQTT or HTTP source, open the source and select **Discover readings**:

- **MQTT:** listens briefly to a topic filter (default `#`, 1–15 seconds, up to 500 messages) without persisting data.
- **HTTP:** fetches up to 10 request paths (for example `/metrics` or `/v1/status`) once.

Aberration inspects the observed JSON payloads, proposes candidate devices, topics/paths, RFC 6901 JSON Pointers and value types alongside sample values, and merges the rows you check into the catalogue. Newly discovered readings stay **Off** until you enable recording.

## Readings

Each reading tracks one field of a source over time:

| Property | Meaning |
| --- | --- |
| **Topic, request path or metric name** | Where the measurement arrives: an MQTT topic (`plant/cooling`), an HTTP path (`/v1/stations/7/latest`), or a push/OTLP series key (`service/metric` or `service/instance/metric{k=v}`). |
| **Payload field** | RFC 6901 JSON Pointer extracting the value from an MQTT message or HTTP JSON reply (for example `/sensors/pressure`). Multiple readings can extract different fields from one payload. |
| **Value type and unit** | **Number** readings store full time-series history and can feed monitors. **Boolean**, **Text** and **Identifier** readings persist latest state only. |
| **Source timestamp** | Optional JSON Pointer (MQTT and HTTP) naming when the source measured the value. Prevents duplicate storage when an HTTP endpoint repeats an unchanged reading, and enables persistent MQTT broker sessions across restarts. |
| **Longest expected quiet** | Optional silence threshold in minutes (`1–43,200`) for numeric readings. When unset, a live monitor learns the reading's rhythm over 24 hours and raises a silence alarm after 1.5× its longest normal pause. |
| **Device and category** | Optional grouping under the source. Readings without a device sit directly under their broker. |

Renaming a reading or moving it between categories preserves its stable ID, recorded history and active monitors.

## Recording

Saving a catalogue definition records nothing. Recording is configured explicitly at the broker, topic or individual reading level:

| Policy | Effect |
| --- | --- |
| **Off** | No persistent upstream subscription and no stored history. Existing recorded history is preserved. |
| **Every message** | Records every fresh numeric observation as it arrives (MQTT and Push sources). |
| **At intervals** | Records the latest fresh observation every `1` to `3,600` seconds without backfilling quiet periods (MQTT and HTTP sources; HTTP sources always poll at intervals). |
| **Same as above** | Inherits the policy configured on the parent topic or broker. |

To change recording:

1. Select a broker, topic or reading on **Sources** and open the **Recording** tab (or use **Record** / **Stop** on a broker row).
2. Pick a policy and review which readings are affected. Newly added readings stay **Off** unless you explicitly include them.
3. Click **Apply**. If turning recording off or changing a reading's cadence affects a running monitor, Aberration lists the monitor and asks for confirmation to stop it first.

## Live preview

For unrecorded MQTT and HTTP readings, **View live** opens a temporary, bounded in-memory subscription so you can verify connectivity and payload parsing before committing storage. **Stop live view** closes the session immediately, and abandoned preview leases expire automatically after 45 seconds. Live previews never write to the database or alter recording policies.

## Import and export

**Settings → Catalogue** exports the entire catalogue as a single `aberration-system` JSON file and imports one in its place. Imports display a structural diff for confirmation before saving, never carry credentials or push tokens, and leave newly introduced readings **Off** until recording is applied.

## Catalogue limits

| Resource | Maximum |
| --- | --- |
| Sources (brokers / APIs / push endpoints) | 128 |
| Devices | 2,048 |
| Readings | 4,096 |
| Collections | 128 |
| Catalogue document size | 1 MiB |
| Single MQTT or HTTP payload | 64 KiB |
