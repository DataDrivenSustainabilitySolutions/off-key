import { useEffect, useState } from "react";
import { FormDialog } from "@/components/FormDialog";
import { SettingsGroup, SettingsRow } from "@/components/SettingsGroup";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PasswordInput } from "@/components/ui/password-input";
import { Label } from "@/components/ui/label";
import { useConfirm } from "@/hooks/use-confirm";
import { systemApi } from "@/domain/system/systemApi";
import { getErrorMessage } from "@/lib/errors";
import { LOCALE } from "@/lib/locale";
import type {
  SourceCredentialMetadata,
  SourceCredentialWrite,
} from "@/types/api.generated";

type Protocol = SourceCredentialWrite["protocol"];
type Kind = SourceCredentialWrite["kind"];

type Draft = {
  id: string;
  replacing: boolean;
  protocol: Protocol;
  kind: Kind;
  username: string;
  password: string;
  token: string;
  header: string;
};

const EMPTY_DRAFT: Draft = {
  id: "",
  replacing: false,
  protocol: "mqtt",
  kind: "userpass",
  username: "",
  password: "",
  token: "",
  header: "",
};

const HELP =
  "Encrypted MQTT and HTTP source credentials stored in PostgreSQL. " +
  "Reference a credential by name in a broker or HTTP source; secrets are " +
  "never shown again after saving and never exported with the catalogue.";

function credentialSummary(item: SourceCredentialMetadata): string {
  const parts: string[] = [item.protocol.toUpperCase(), item.kind];
  if (item.username) parts.push(`user ${item.username}`);
  if (item.header) parts.push(`header ${item.header}`);
  if (item.secret_hint) parts.push(item.secret_hint);
  if (item.needs_rotation) parts.push("needs key rotation");
  return parts.join(" · ");
}

function defaultKind(protocol: Protocol): Kind {
  return protocol === "mqtt" ? "userpass" : "bearer";
}

function buildWritePayload(draft: Draft): SourceCredentialWrite {
  if (draft.protocol === "mqtt" || draft.kind === "basic") {
    return {
      protocol: draft.protocol,
      kind: draft.kind,
      username: draft.username,
      password: draft.password,
    };
  }
  return {
    protocol: "http",
    kind: draft.kind,
    token: draft.token,
    ...(draft.kind === "header" ? { header: draft.header.trim() } : {}),
  };
}

/** Envelope-encrypted MQTT/HTTP source credentials, managed in Settings -> Catalogue. */
export function SourceCredentialsSection({ canEdit }: { canEdit: boolean }) {
  const [items, setItems] = useState<SourceCredentialMetadata[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [confirm, confirmation] = useConfirm();

  useEffect(() => {
    const controller = new AbortController();
    void systemApi
      .listCredentials({ signal: controller.signal })
      .then((list) => {
        if (!controller.signal.aborted) setItems(list);
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setError(getErrorMessage(failure));
      });
    return () => controller.abort();
  }, []);

  const hasStaleKek = items.some((item) => item.needs_rotation);

  const openAdd = () => {
    setError("");
    setNotice("");
    setDraft({ ...EMPTY_DRAFT });
  };

  const openReplace = (item: SourceCredentialMetadata) => {
    setError("");
    setNotice("");
    setDraft({
      id: item.id,
      replacing: true,
      protocol: item.protocol,
      kind: item.kind,
      username: item.username ?? "",
      password: "",
      token: "",
      header: item.header ?? "",
    });
  };

  const save = async () => {
    if (!draft) return;
    const id = draft.id.trim();
    if (!id) {
      setError("Enter a credential name.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = await systemApi.upsertCredential(id, buildWritePayload(draft));
      setItems((current) => {
        const exists = current.some((entry) => entry.id === saved.id);
        const next = exists
          ? current.map((entry) => (entry.id === saved.id ? saved : entry))
          : [...current, saved];
        return next.sort((a, b) => a.id.localeCompare(b.id, LOCALE));
      });
      setDraft(null);
      setNotice(`Credential "${saved.id}" saved.`);
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (item: SourceCredentialMetadata) => {
    const approved = await confirm({
      title: `Delete credential "${item.id}"?`,
      description:
        "Sources that still reference this name cannot delete it until their reference is cleared.",
      confirmLabel: "Delete credential",
      destructive: true,
    });
    if (!approved) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await systemApi.deleteCredential(item.id);
      setItems((current) => current.filter((entry) => entry.id !== item.id));
      setNotice(`Credential "${item.id}" deleted.`);
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const rotate = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await systemApi.rotateCredentialKek();
      const refreshed = await systemApi.listCredentials();
      setItems(refreshed);
      setNotice(
        result.rotated === 0
          ? "All stored credentials already use the current encryption key."
          : `Re-encrypted ${result.rotated} ${result.rotated === 1 ? "credential" : "credentials"} under the current encryption key.`,
      );
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <SettingsGroup
        title="Source credentials"
        help={HELP}
        actions={
          canEdit && (
            <>
              {hasStaleKek && (
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => void rotate()}
                >
                  Rotate key
                </Button>
              )}
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={openAdd}
              >
                Add credential
              </Button>
            </>
          )
        }
        footer={
          <>
            {error && !draft && (
              <p role="alert" className="text-destructive">
                {error}
              </p>
            )}
            {notice && <p role="status">{notice}</p>}
          </>
        }
      >
        {items.length ? (
          <ul aria-label="Source credentials" className="app-settings-list">
            {items.map((item) => (
              <li key={item.id}>
                <SettingsRow
                  className="is-wrapping"
                  label={item.id}
                  detail={credentialSummary(item)}
                >
                  {canEdit && (
                    <>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busy}
                        onClick={() => openReplace(item)}
                      >
                        Replace
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        className="text-destructive hover:text-destructive"
                        disabled={busy}
                        onClick={() => void remove(item)}
                      >
                        Delete
                      </Button>
                    </>
                  )}
                </SettingsRow>
              </li>
            ))}
          </ul>
        ) : (
          <SettingsRow
            label="No stored credentials yet"
            detail="Add a credential here, then select its name in a broker or HTTP source."
          />
        )}
      </SettingsGroup>

      <FormDialog
        open={draft !== null}
        title={
          draft?.replacing
            ? `Replace credential "${draft.id}"`
            : "Add source credential"
        }
        description="Secrets are encrypted with AES-256-GCM before being stored and are never displayed again."
        submitLabel={draft?.replacing ? "Replace credential" : "Save credential"}
        busyLabel="Saving…"
        busy={busy}
        error={error}
        onSubmit={() => void save()}
        onClose={() => {
          setDraft(null);
          setError("");
        }}
      >
        {draft && (
          <div className="space-y-4">
            <div className="space-y-2">
              <Label htmlFor="source-cred-id">Credential name</Label>
              <Input
                id="source-cred-id"
                value={draft.id}
                disabled={draft.replacing}
                placeholder="plant-mqtt"
                maxLength={64}
                pattern="^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
                required
                onChange={(event) =>
                  setDraft({ ...draft, id: event.target.value })
                }
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="source-cred-protocol">Protocol</Label>
              <select
                id="source-cred-protocol"
                className="app-settings-select w-full"
                value={draft.protocol}
                disabled={draft.replacing}
                onChange={(event) => {
                  const protocol = event.target.value as Protocol;
                  setDraft({
                    ...draft,
                    protocol,
                    kind: defaultKind(protocol),
                    username: "",
                    password: "",
                    token: "",
                    header: "",
                  });
                }}
              >
                <option value="mqtt">MQTT</option>
                <option value="http">HTTP</option>
              </select>
            </div>
            {draft.protocol === "http" && (
              <div className="space-y-2">
                <Label htmlFor="source-cred-kind">Authentication type</Label>
                <select
                  id="source-cred-kind"
                  className="app-settings-select w-full"
                  value={draft.kind}
                  onChange={(event) =>
                    setDraft({
                      ...draft,
                      kind: event.target.value as Kind,
                      username: "",
                      password: "",
                      token: "",
                      header: "",
                    })
                  }
                >
                  <option value="bearer">Bearer token</option>
                  <option value="basic">Basic (username &amp; password)</option>
                  <option value="header">Custom header token</option>
                </select>
              </div>
            )}
            {draft.protocol === "mqtt" || draft.kind === "basic" ? (
              <>
                <div className="space-y-2">
                  <Label htmlFor="source-cred-username">Username</Label>
                  <Input
                    id="source-cred-username"
                    value={draft.username}
                    autoComplete="off"
                    maxLength={512}
                    onChange={(event) =>
                      setDraft({ ...draft, username: event.target.value })
                    }
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="source-cred-password">Password</Label>
                  <PasswordInput
                    id="source-cred-password"
                    autoComplete="new-password"
                    value={draft.password}
                    onChange={(event) =>
                      setDraft({ ...draft, password: event.target.value })
                    }
                  />
                </div>
              </>
            ) : (
              <>
                {draft.kind === "header" && (
                  <div className="space-y-2">
                    <Label htmlFor="source-cred-header">Header name</Label>
                    <Input
                      id="source-cred-header"
                      value={draft.header}
                      placeholder="X-API-Key"
                      maxLength={64}
                      required
                      onChange={(event) =>
                        setDraft({ ...draft, header: event.target.value })
                      }
                    />
                  </div>
                )}
                <div className="space-y-2">
                  <Label htmlFor="source-cred-token">Token</Label>
                  <PasswordInput
                    id="source-cred-token"
                    autoComplete="new-password"
                    value={draft.token}
                    required
                    onChange={(event) =>
                      setDraft({ ...draft, token: event.target.value })
                    }
                  />
                </div>
              </>
            )}
          </div>
        )}
      </FormDialog>
      {confirmation}
    </>
  );
}
