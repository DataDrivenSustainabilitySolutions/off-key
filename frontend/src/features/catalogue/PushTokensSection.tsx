import { useEffect, useRef, useState } from "react";
import { FormDialog } from "@/components/FormDialog";
import { SettingsGroup, SettingsRow } from "@/components/SettingsGroup";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useConfirm } from "@/hooks/use-confirm";
import { systemApi } from "@/domain/system/systemApi";
import { getApiUrl } from "@/lib/api-config";
import { getErrorMessage } from "@/lib/errors";
import { LOCALE } from "@/lib/locale";
import type { IngestTokenSummary } from "@/types/api.generated";

type Issued = { name: string; token: string };

const INGEST_ADDRESS = new URL(getApiUrl("/v1/ingest"), window.location.origin).href;
const OTLP_ADDRESS = new URL(getApiUrl("/v1/ingest/otlp"), window.location.origin).href;

const HELP =
  `Send batches to ${INGEST_ADDRESS} (JSON or NDJSON) or ${OTLP_ADDRESS} (OTLP/HTTP JSON) ` +
  "with Authorization: Bearer <token>. Each token is scoped to this push source and stops working immediately when revoked.";

function tokenDetail(item: IngestTokenSummary): string {
  const parts = [`Token ending in ${item.token_hint}`];
  if (item.last_used_at) {
    parts.push(`last used ${new Date(item.last_used_at).toLocaleString(LOCALE)}`);
  }
  return parts.join(" · ");
}

/** Source-scoped push ingest tokens, shown below recording controls on a push source. */
export function PushTokensSection({
  connectionId,
  canEdit,
}: {
  connectionId: string;
  canEdit: boolean;
}) {
  const [tokens, setTokens] = useState<IngestTokenSummary[]>([]);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [issued, setIssued] = useState<Issued | null>(null);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [confirm, confirmation] = useConfirm();
  const tokenField = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!canEdit) return;
    const controller = new AbortController();
    void systemApi
      .listIngestTokens(connectionId, { signal: controller.signal })
      .then((list) => {
        if (!controller.signal.aborted) {
          setError("");
          setTokens(list);
        }
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setError(getErrorMessage(failure));
      });
    return () => controller.abort();
  }, [connectionId, canEdit]);

  useEffect(() => {
    if (issued) tokenField.current?.focus();
  }, [issued]);

  if (!canEdit) return null;

  const create = async () => {
    const trimmed = name.trim();
    if (!trimmed) {
      setError("Enter a token name.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const { token, ...summary } = await systemApi.createIngestToken(
        connectionId,
        { name: trimmed },
      );
      setTokens((current) => [summary, ...current]);
      setCreating(false);
      setName("");
      setCopied(false);
      setIssued({ name: summary.name, token });
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (item: IngestTokenSummary) => {
    const approved = await confirm({
      title: `Revoke token "${item.name}"?`,
      description:
        "Clients using this token will receive 401 immediately. Existing telemetry is kept.",
      confirmLabel: "Revoke token",
      destructive: true,
    });
    if (!approved) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await systemApi.revokeIngestToken(connectionId, item.id);
      setTokens((current) => current.filter((entry) => entry.id !== item.id));
      setNotice(`Token "${item.name}" revoked.`);
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const copy = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
    } catch {
      setError("The token could not be copied. Select it and copy it by hand.");
    }
  };

  return (
    <div className="source-tokens">
      <SettingsGroup
        title="Ingest tokens"
        help={HELP}
        actions={
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => {
              setError("");
              setNotice("");
              setName("");
              setCreating(true);
            }}
          >
            New token
          </Button>
        }
        footer={
          <>
            {error && !creating && !issued && (
              <p role="alert" className="text-destructive">
                {error}
              </p>
            )}
            {notice && <p role="status">{notice}</p>}
          </>
        }
      >
        {tokens.length ? (
          <ul aria-label="Ingest tokens" className="app-settings-list">
            {tokens.map((item) => (
              <li key={item.id}>
                <SettingsRow
                  className="is-wrapping"
                  label={item.name}
                  detail={tokenDetail(item)}
                >
                  <Button
                    variant="outline"
                    size="sm"
                    className="text-destructive hover:text-destructive"
                    disabled={busy}
                    onClick={() => void revoke(item)}
                  >
                    Revoke
                  </Button>
                </SettingsRow>
              </li>
            ))}
          </ul>
        ) : (
          <SettingsRow
            label="No ingest tokens yet"
            detail="Create a scoped token to authorize POST /v1/ingest writes for this source."
          />
        )}
      </SettingsGroup>

      <FormDialog
        open={creating || issued !== null}
        title={issued ? `Token for ${issued.name}` : "New ingest token"}
        description={
          issued ? (
            <>
              Copy the token now. It is not shown again. Send batches to{" "}
              <span className="font-mono break-all">{INGEST_ADDRESS}</span> with
              it as your bearer token.
            </>
          ) : (
            "The token is scoped only to this push source and is shown once."
          )
        }
        submitLabel={
          issued ? (copied ? "Copied" : "Copy token") : "Create token"
        }
        busyLabel="Creating…"
        cancelLabel={issued ? "Done" : "Cancel"}
        busy={busy}
        error={error}
        onSubmit={() => {
          if (issued) void copy(issued.token);
          else void create();
        }}
        onClose={() => {
          setCreating(false);
          setIssued(null);
          setCopied(false);
          setError("");
        }}
      >
        {issued ? (
          <div className="grid gap-1.5">
            <Label htmlFor="issued-ingest-token">Scoped bearer token</Label>
            <Input
              id="issued-ingest-token"
              ref={tokenField}
              readOnly
              className="font-mono"
              value={issued.token}
              onFocus={(event) => event.target.select()}
            />
          </div>
        ) : (
          <div className="grid gap-1.5">
            <Label htmlFor="push-token-name">Token name</Label>
            <Input
              id="push-token-name"
              value={name}
              autoComplete="off"
              placeholder="Edge gateway #1"
              maxLength={120}
              required
              onChange={(event) => setName(event.target.value)}
            />
          </div>
        )}
      </FormDialog>
      {confirmation}
    </div>
  );
}
