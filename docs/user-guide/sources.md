# Sources

A source is an MQTT broker or an HTTP API. Describe it once in the catalogue, then switch recording on for the readings you want to keep.

Aberration only reads from sources. It subscribes to MQTT topics or sends `GET` requests, and sends nothing back.

## Add a source

**Add** on the Sources page adds brokers, devices, readings and collections. It needs the permission to manage sources.

| Type | You give | Aberration |
| --- | --- | --- |
| **MQTT broker** | Host, port, transport and TLS | Subscribes to the topics of its readings. |
| **HTTP API** | Host, port and scheme | Asks each reading's request path at an interval. |

Which hosts and APIs may be reached, and with which credentials, is set by your operator. See [Catalogue and collection](../operations/system-collection.md).

## Readings

A reading is one field of a source over time.

| Field | Meaning |
| --- | --- |
| Topic or request path | Where the value arrives, such as `weather/roof` or `/v1/stations/7/latest`. |
| Payload field | The JSON Pointer of the value in the message or reply. Several readings may read different fields of one topic. |
| Value type and unit | Numbers are recorded as history and can be monitored. Boolean, text and identifier readings keep their latest state only. |
| Device | Optional. Readings without a device sit directly under their broker. |
| Source timestamp | HTTP only. The field that states when the value was measured, so a repeated measurement is recorded once. |

Renaming a reading keeps its history and its monitors.

## Recording

Saving a definition records nothing. Recording is switched on per broker, topic or reading.

![The Recording control of a reading: Same as above, Off, Every message, or At intervals with a number of seconds.](../assets/product/recording-light.webp#only-light)
![The Recording control of a reading: Same as above, Off, Every message, or At intervals with a number of seconds.](../assets/product/recording-dark.webp#only-dark)

| Choice | Effect |
| --- | --- |
| **Off** | No subscription and no storage. |
| **Every message** | Each fresh numeric value is recorded. |
| **At intervals** | The latest value is recorded every 1 to 3,600 seconds. Quiet streams are not filled. |
| **Same as above** | Follows the rule of the topic or broker above. |

1. Choose a broker, topic or reading in the catalogue and open **Sources**.
2. Choose how it records. The preview counts the readings affected.
3. **Apply**.

Readings added later stay off until you include them. Changing what an active monitor reads, or how often, asks you to stop that monitor first.

An HTTP API has no messages of its own, so its readings record at intervals, starting at one request a minute.

## Live view

**View live** previews a configured source whose recording is off. **Stop live view** ends it. A preview stores nothing and does not switch recording on.

## Import and export

**Settings → Catalogue** exports the catalogue as one JSON document and imports one in its place. An import shows its counts for review before it replaces anything, and never starts a connection or recording.

## Limits

| | Limit |
| --- | --- |
| Brokers | 128 |
| Devices | 2,048 |
| Readings | 4,096 |
| Collections | 128 |
| HTTP reply size | 64 KiB |
