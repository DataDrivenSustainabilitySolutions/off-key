import { useMemo, useState } from "react";
import { FormDialog } from "@/components/FormDialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { systemApi } from "@/domain/system/systemApi";
import {
  discoveredStreamKey,
  mergeDiscoveredEntities,
} from "@/domain/system/systemDocument";
import { getErrorMessage } from "@/lib/errors";
import type {
  DiscoveredStream,
  SourceDiscoveryResult,
} from "@/types/api.generated";
import type { SystemConnection, SystemDocument } from "@/types/system";

type Props = {
  open: boolean;
  connection: SystemConnection;
  document: SystemDocument;
  revision: number;
  onSave: (document: SystemDocument, revision: number) => Promise<boolean>;
  onClose: () => void;
};

function parsePaths(raw: string): string[] {
  return raw
    .split(/[\n,]/)
    .map((entry) => entry.trim())
    .filter(Boolean);
}

/** Bounded MQTT/HTTP auto-discovery dialog that lets the user review and save discovered readings. */
export function SourceDiscoveryDialog({
  open,
  connection,
  document,
  revision,
  onSave,
  onClose,
}: Props) {
  const isHttp = connection.protocol === "http";
  const [topicFilter, setTopicFilter] = useState("#");
  const [durationSeconds, setDurationSeconds] = useState("5");
  const [maxMessages, setMaxMessages] = useState("200");
  const [pathsText, setPathsText] = useState("/metrics");
  const [timeoutSeconds, setTimeoutSeconds] = useState("10");
  const [result, setResult] = useState<SourceDiscoveryResult | null>(null);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const existingKeys = useMemo(
    () =>
      new Set(
        document.readings
          .filter((item) => item.broker_id === connection.id)
          .map((item) => discoveredStreamKey(item.topic, item.payload_pointer)),
      ),
    [document.readings, connection.id],
  );

  const novelStreams = useMemo(
    () =>
      (result?.streams ?? []).filter(
        (item) =>
          !existingKeys.has(discoveredStreamKey(item.topic, item.payload_pointer)),
      ),
    [result, existingKeys],
  );

  const resetAndClose = () => {
    setResult(null);
    setSelected(new Set());
    setError("");
    onClose();
  };

  const runDiscovery = async () => {
    setError("");
    if (isHttp) {
      const paths = parsePaths(pathsText);
      if (!paths.length) {
        setError("Enter at least one request path starting with /.");
        return;
      }
      setBusy(true);
      try {
        const discovered = await systemApi.discoverSource({
          connection_id: connection.id,
          paths,
          timeout_seconds: Math.min(15, Math.max(1, Number(timeoutSeconds) || 10)),
        });
        setResult(discovered);
        setSelected(
          new Set(
            discovered.streams
              .map((item) => discoveredStreamKey(item.topic, item.payload_pointer))
              .filter((key) => !existingKeys.has(key)),
          ),
        );
      } catch (failure) {
        setError(getErrorMessage(failure));
      } finally {
        setBusy(false);
      }
      return;
    }

    setBusy(true);
    try {
      const discovered = await systemApi.discoverSource({
        connection_id: connection.id,
        topic_filter: topicFilter.trim() || "#",
        duration_seconds: Math.min(15, Math.max(0.5, Number(durationSeconds) || 5)),
        max_messages: Math.min(500, Math.max(1, Math.round(Number(maxMessages) || 200))),
      });
      setResult(discovered);
      setSelected(
        new Set(
          discovered.streams
            .map((item) => discoveredStreamKey(item.topic, item.payload_pointer))
            .filter((key) => !existingKeys.has(key)),
        ),
      );
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const saveDiscovered = async () => {
    if (!result) return;
    const chosen: DiscoveredStream[] = result.streams.filter((item) =>
      selected.has(discoveredStreamKey(item.topic, item.payload_pointer)),
    );
    if (!chosen.length) {
      resetAndClose();
      return;
    }
    setBusy(true);
    setError("");
    try {
      const next = mergeDiscoveredEntities(
        document,
        connection.id,
        result.devices,
        chosen,
      );
      if (await onSave(next, revision)) {
        resetAndClose();
      } else {
        setError("The catalogue changed while saving. Reload and try again.");
      }
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const toggle = (key: string, checked: boolean) => {
    setSelected((current) => {
      const next = new Set(current);
      if (checked) next.add(key);
      else next.delete(key);
      return next;
    });
  };

  const toggleAll = (checked: boolean) => {
    setSelected(
      checked
        ? new Set(
            novelStreams.map((item) =>
              discoveredStreamKey(item.topic, item.payload_pointer),
            ),
          )
        : new Set(),
    );
  };

  return (
    <FormDialog
      open={open}
      title={`Discover readings · ${connection.label}`}
      description={
        result
          ? `Inspected ${result.messages_inspected} ${result.messages_inspected === 1 ? "payload" : "payloads"} in ${result.duration_ms} ms. Select readings to add to the catalogue.`
          : isHttp
            ? "Send one bounded GET to each path and infer numeric, boolean, and text JSON fields."
            : "Listen briefly to a topic filter and infer devices, topics, and JSON fields without recording."
      }
      submitLabel={
        result
          ? selected.size > 0
            ? `Add ${selected.size} ${selected.size === 1 ? "reading" : "readings"}`
            : "Close"
          : "Run discovery"
      }
      busyLabel={result ? "Saving…" : "Discovering…"}
      cancelLabel={result ? "Back" : "Cancel"}
      busy={busy}
      error={error}
      onSubmit={() => void (result ? saveDiscovered() : runDiscovery())}
      onClose={() => {
        if (result) {
          setResult(null);
          setSelected(new Set());
          setError("");
          return;
        }
        resetAndClose();
      }}
    >
      {!result ? (
        <div className="space-y-4">
          {isHttp ? (
            <>
              <div className="space-y-2">
                <Label htmlFor="discover-http-paths">Request paths</Label>
                <textarea
                  id="discover-http-paths"
                  className="app-settings-select w-full min-h-[84px] p-2"
                  value={pathsText}
                  placeholder="/metrics"
                  onChange={(event) => setPathsText(event.target.value)}
                  required
                />
                <small className="ex-muted">
                  One path per line (up to 10), each starting with /.
                </small>
              </div>
              <div className="space-y-2">
                <Label htmlFor="discover-http-timeout">Timeout (seconds)</Label>
                <Input
                  id="discover-http-timeout"
                  type="number"
                  min={1}
                  max={15}
                  value={timeoutSeconds}
                  onChange={(event) => setTimeoutSeconds(event.target.value)}
                />
              </div>
            </>
          ) : (
            <>
              <div className="space-y-2">
                <Label htmlFor="discover-mqtt-filter">Topic filter</Label>
                <Input
                  id="discover-mqtt-filter"
                  value={topicFilter}
                  placeholder="#"
                  maxLength={256}
                  required
                  onChange={(event) => setTopicFilter(event.target.value)}
                />
              </div>
              <div className="sp-system-field-pair">
                <div className="space-y-2">
                  <Label htmlFor="discover-mqtt-duration">
                    Listen duration (s)
                  </Label>
                  <Input
                    id="discover-mqtt-duration"
                    type="number"
                    min={1}
                    max={15}
                    value={durationSeconds}
                    onChange={(event) => setDurationSeconds(event.target.value)}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="discover-mqtt-max">Max messages</Label>
                  <Input
                    id="discover-mqtt-max"
                    type="number"
                    min={1}
                    max={500}
                    value={maxMessages}
                    onChange={(event) => setMaxMessages(event.target.value)}
                  />
                </div>
              </div>
            </>
          )}
        </div>
      ) : (
        <div className="space-y-3">
          {result.truncated && (
            <p className="ex-muted" role="status">
              Discovery reached a safety cap and stopped early. Narrow the filter
              if you expected more readings.
            </p>
          )}
          {result.errors.length > 0 && (
            <ul role="alert" className="text-destructive text-sm space-y-1">
              {result.errors.map((entry, idx) => (
                <li key={`${entry.path}-${idx}`}>
                  <code>{entry.path}</code>: {entry.error}
                </li>
              ))}
            </ul>
          )}
          {result.streams.length === 0 ? (
            <p className="ex-muted">
              No readings were found. Check the {isHttp ? "paths" : "topic filter"} and
              try again.
            </p>
          ) : (
            <fieldset className="source-readings source-discovery-list" disabled={busy}>
              <legend>
                Discovered readings ({result.streams.length})
                <span>
                  <button
                    type="button"
                    disabled={
                      novelStreams.length === 0 ||
                      selected.size === novelStreams.length
                    }
                    onClick={() => toggleAll(true)}
                  >
                    All
                  </button>
                  <button
                    type="button"
                    disabled={selected.size === 0}
                    onClick={() => toggleAll(false)}
                  >
                    None
                  </button>
                </span>
              </legend>
              {result.streams.map((stream) => {
                const key = discoveredStreamKey(
                  stream.topic,
                  stream.payload_pointer,
                );
                const alreadyAdded = existingKeys.has(key);
                return (
                  <label key={key}>
                    <input
                      type="checkbox"
                      checked={!alreadyAdded && selected.has(key)}
                      disabled={alreadyAdded}
                      onChange={(event) => toggle(key, event.target.checked)}
                    />
                    <span>
                      {stream.label}
                      <em>
                        {" "}
                        · {stream.value_type}
                        {alreadyAdded
                          ? " · already added"
                          : ` · ${String(stream.sample_value)}`}
                      </em>
                      <small>
                        {stream.topic}
                        {stream.payload_pointer ? ` → ${stream.payload_pointer}` : ""}
                      </small>
                    </span>
                  </label>
                );
              })}
            </fieldset>
          )}
        </div>
      )}
    </FormDialog>
  );
}
