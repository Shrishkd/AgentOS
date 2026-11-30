import { KeyRound } from "lucide-react";
import type { HttpAuth } from "./api";

/** Form state for sending a workspace secret. "none" sends nothing. */
export interface AuthDraft {
  type: HttpAuth["type"] | "none";
  secret: string;
  name: string;
}

export const authDraft = (auth: HttpAuth | null | undefined, secrets: string[]): AuthDraft => ({
  type: auth?.type ?? "none",
  secret: auth?.secret ?? secrets[0] ?? "",
  name: auth?.name ?? "",
});

/** The auth object the API expects, or undefined for no authentication. */
export function authBody(draft: AuthDraft): HttpAuth | undefined {
  if (draft.type === "none") return undefined;
  return { type: draft.type, secret: draft.secret, ...(draft.type === "bearer" ? {} : { name: draft.name.trim() }) };
}

/** Where a secret goes, in words: "Bearer token from weather_key". */
export function authLabel(auth: HttpAuth) {
  const where = auth.type === "bearer" ? "Bearer token" : auth.type === "header" ? auth.name + " header" : "?" + auth.name;
  return where + " from " + auth.secret;
}

export function AuthFields({
  secrets,
  value,
  onChange,
}: {
  secrets: string[];
  value: AuthDraft;
  onChange: (draft: AuthDraft) => void;
}) {
  const set = (patch: Partial<AuthDraft>) => onChange({ ...value, ...patch });
  return (
    <fieldset className="choice-group">
      <legend>Authentication</legend>
      <div className="form-grid">
        <label>
          Send a secret
          <select value={value.type} onChange={(e) => set({ type: e.target.value as AuthDraft["type"] })}>
            <option value="none">No authentication</option>
            <option value="bearer">Bearer token (Authorization header)</option>
            <option value="header">Custom header</option>
            <option value="query">Query parameter</option>
          </select>
        </label>
        {value.type !== "none" && (
          <label>
            Secret
            <select required value={value.secret} onChange={(e) => set({ secret: e.target.value })}>
              {!secrets.includes(value.secret) && (
                <option value={value.secret}>{value.secret || "Choose a secret"}</option>
              )}
              {secrets.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </label>
        )}
        {(value.type === "header" || value.type === "query") && (
          <label>
            {value.type === "header" ? "Header name" : "Parameter name"}
            <input
              required
              value={value.name}
              onChange={(e) => set({ name: e.target.value })}
              pattern="[A-Za-z0-9_\-]{1,64}"
              placeholder={value.type === "header" ? "X-Api-Key" : "appid"}
            />
          </label>
        )}
      </div>
      {value.type !== "none" && !secrets.length && (
        <p className="availability warn">Add a secret under Workspace secrets first.</p>
      )}
      <p className="hint with-icon">
        <KeyRound size={15} />
        <span>The worker adds the secret when it sends a request. The model and reviewers never see it.</span>
      </p>
    </fieldset>
  );
}
