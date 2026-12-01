import { useState, type FormEvent } from "react";
import { CircleAlert, KeyRound, Plus, Trash2 } from "lucide-react";
import { request, time, usePages, type Secret, type Session } from "./api";
import { More, Panel, ResultState, Table, useAction } from "./ui";

/** Save a new value. The field is a password input and is cleared as soon as the request succeeds. */
function SecretForm({
  s,
  name,
  done,
  cancel,
}: {
  s: Session;
  name?: string;
  done: () => void;
  cancel: () => void;
}) {
  const [value, setValue] = useState(""),
    action = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const target = name ?? String(new FormData(e.currentTarget).get("name")).trim();
    void action.perform(async () => {
      await request(s, "/secrets/" + encodeURIComponent(target), {
        method: "PUT",
        body: JSON.stringify({ value: value.trim() }),
      });
      setValue("");
      done();
    });
  }
  return (
    <form
      className="editor secret-form"
      onSubmit={submit}
      aria-label={name ? "Replace " + name : "Add a secret"}
      autoComplete="off"
    >
      <div className="form-grid">
        {!name && (
          <label>
            Secret name
            <input
              name="name"
              required
              pattern="[a-z][a-z0-9_]{1,63}"
              title="2 to 64 lowercase letters, digits or underscores, starting with a letter"
              placeholder="weather_api_key"
            />
          </label>
        )}
        <label>
          {name ? "New value for " + name : "Value"}
          <input
            type="password"
            required
            maxLength={4096}
            autoComplete="new-password"
            spellCheck={false}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
        </label>
      </div>
      <p className="hint">The value is encrypted for the workers when you save it. Nobody can read it back.</p>
      {action.error}
      <div className="actions">
        <button className="primary" disabled={action.busy}>
          {name ? "Replace value" : "Save secret"}
        </button>
        <button type="button" className="refresh" onClick={cancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** A deletion breaks every tool that sends the secret, so it names them before it happens. */
function DeleteSecret({
  s,
  secret,
  done,
  cancel,
}: {
  s: Session;
  secret: Secret;
  done: () => void;
  cancel: () => void;
}) {
  const action = useAction();
  function remove() {
    void action.perform(async () => {
      await request(s, "/secrets/" + encodeURIComponent(secret.name), { method: "DELETE" });
      done();
    });
  }
  return (
    <div className="confirm-delete" role="group" aria-label={"Delete " + secret.name}>
      <p>
        Delete <code>{secret.name}</code>?{" "}
        {secret.used_by.length > 0
          ? secret.used_by.join(", ") + " will fail until you add it again."
          : "No enabled tool uses it."}
      </p>
      <button className="refresh danger" disabled={action.busy} onClick={remove}>
        Delete
      </button>
      <button className="refresh" onClick={cancel}>
        Keep
      </button>
      {action.error}
    </div>
  );
}

export function WorkspaceSecrets({ s, admin }: { s: Session; admin: boolean }) {
  const secrets = usePages<Secret>(s, "/secrets"),
    [editing, setEditing] = useState<string | "new" | null>(null),
    [deleting, setDeleting] = useState<Secret | null>(null);
  const items = secrets.data?.pages.flatMap((p) => p.items) ?? [];
  const refresh = () => void secrets.refetch();
  return (
    <Panel
      id="workspace-secrets"
      title="Workspace secrets"
      action={
        admin &&
        !editing && (
          <button
            className="primary"
            onClick={() => {
              setDeleting(null);
              setEditing("new");
            }}
          >
            <Plus size={15} /> Add secret
          </button>
        )
      }
    >
      <div className="http-tools">
        <p className="hint with-icon">
          <KeyRound size={15} />
          <span>
            API keys and tokens for HTTP tools. They are encrypted so that only workers can open them, while sending a
            call. The model, reviewers and the API never see a value.
          </span>
        </p>
        {editing && (
          <SecretForm
            s={s}
            name={editing === "new" ? undefined : editing}
            key={editing}
            done={() => {
              setEditing(null);
              refresh();
            }}
            cancel={() => setEditing(null)}
          />
        )}
        {deleting && (
          <DeleteSecret
            s={s}
            secret={deleting}
            key={deleting.id}
            done={() => {
              setDeleting(null);
              refresh();
            }}
            cancel={() => setDeleting(null)}
          />
        )}
      </div>
      <ResultState query={secrets} />
      {secrets.data && (
        <div className="secrets-list">
          <Table
            headers={["Secret", "Version", "Updated", "Used by", ...(admin ? [""] : [])]}
            empty={admin ? "No secrets yet. Add one to let an HTTP tool authenticate." : "No secrets yet."}
            rows={items.map((secret) => ({
              key: secret.id,
              cells: [
                <>
                  <code className="secret-name">{secret.name}</code>
                  {!secret.current && (
                    <span className="badge warn" title="Saved with an earlier key pair. Replace the value.">
                      <CircleAlert size={12} /> Needs a new value
                    </span>
                  )}
                </>,
                "v" + secret.version,
                time(secret.updated_at),
                secret.used_by.length ? secret.used_by.join(", ") : "Not used",
                ...(admin
                  ? [
                      <div className="secret-actions">
                        <button
                          className="refresh"
                          onClick={() => {
                            setDeleting(null);
                            setEditing(secret.name);
                          }}
                        >
                          Replace
                        </button>
                        <button
                          className="refresh icon-button"
                          aria-label={"Delete " + secret.name}
                          onClick={() => {
                            setEditing(null);
                            setDeleting(secret);
                          }}
                        >
                          <Trash2 size={15} />
                        </button>
                      </div>,
                    ]
                  : []),
              ],
            }))}
          />
        </div>
      )}
      <More query={secrets} />
    </Panel>
  );
}
