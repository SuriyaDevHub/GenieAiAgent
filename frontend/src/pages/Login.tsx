import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Field, Input, MessageBar, MessageBarBody } from "@fluentui/react-components";
import { api, AuthInfo } from "../api/client";
import { resetSession } from "../api/auth";

const ENV_TEXT: Record<string, string> = {
  dev: "Development – test data only",
  uat: "UAT – test environment, no real user emails",
  prod: "PRODUCTION",
};

export default function Login() {
  const qc = useQueryClient();
  const info = useQuery({ queryKey: ["auth-info"], queryFn: () => api.get<AuthInfo>("/auth/info") });
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => api.post("/auth/login", { username: username.trim(), password }),
    onSuccess: () => { setPassword(""); resetSession(qc); },
    onError: () => setPassword(""),
  });
  const env = info.data?.env;
  return (
    <div className="login-page">
      <form className="login-card" onSubmit={(e) => { e.preventDefault(); login.mutate(); }}>
        {env && (
          <div className={`login-env ${env}`} role="status" aria-label={`Environment ${env.toUpperCase()}`}>
            <strong>{env.toUpperCase()}</strong><span>{ENV_TEXT[env]}</span>
          </div>
        )}
        <h1>Genie Pulse</h1><p className="muted" style={{ margin: 0 }}>AI L1 Production Support</p>
        <p className="muted">Sign in with your company account.</p>
        <Field label="Username" required>
          <Input value={username} onChange={(_, d) => setUsername(d.value)} autoComplete="username" autoFocus />
        </Field>
        <Field label="Password" required>
          <Input type="password" value={password} onChange={(_, d) => setPassword(d.value)} autoComplete="current-password" />
        </Field>
        {login.error && (
          <MessageBar intent="error"><MessageBarBody>{(login.error as Error).message}</MessageBarBody></MessageBar>
        )}
        <Button appearance="primary" type="submit" disabled={!username.trim() || !password || login.isPending}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </Button>
        <p className="muted small">{info.data ? `v${info.data.version}` : ""} · Access is given by AD group (viewer, admin, manager).</p>
      </form>
    </div>
  );
}
