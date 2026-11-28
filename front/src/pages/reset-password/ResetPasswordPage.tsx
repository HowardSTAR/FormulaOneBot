import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { BackButton } from "../../components/BackButton";
import { apiRequest } from "../../helpers/api";
import { PasswordField } from '../../components/PasswordField';
import "../account/AccountPage.css";
import "./ResetPasswordPage.css";

export default function ResetPasswordPage() {
  const { t: translatePage } = usePageLanguage();
  const [searchParams] = useSearchParams();
  const [token, setToken] = useState(() => searchParams.get("token") || "");
  useEffect(() => {
    // Keep the credential only in this page's memory, out of history/Referer.
    const url = new URL(window.location.href);
    if (url.searchParams.has('token')) {
      url.searchParams.delete('token');
      window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
    }
  }, []);
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [complete, setComplete] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    if (password !== confirmation) {
      setError("Пароли не совпадают");
      return;
    }
    setBusy(true);
    try {
      await apiRequest("/api/auth/password/reset", {
        token,
        new_password: password,
        password_confirmation: confirmation,
      }, "POST");
      setPassword("");
      setConfirmation("");
      setToken("");
      setComplete(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Не удалось изменить пароль");
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="account-page reset-password-page">
      <BackButton fallback="/account" />
      <header className="account-hero">
        <h1>{translatePage("Новый пароль")}</h1>
        {token && !complete && <p>{translatePage("Придумайте новый пароль для входа в аккаунт.")}</p>}
      </header>
      <section className="account-card account-auth-card reset-password-card">
        {!token && !complete ? (
          <div className="reset-password-result">
            <h2>{translatePage("Ссылка неполная")}</h2>
            <p>{translatePage("В адресе отсутствует токен восстановления. Запросите новое письмо.")}</p>
            <Link className="account-primary" to="/account">{translatePage("Перейти ко входу")}</Link>
          </div>
        ) : complete ? (
          <div className="reset-password-result">
            <h2>{translatePage("Пароль изменён")}</h2>
            <p>{translatePage("Все прежние сеансы завершены. Войдите с новым паролем.")}</p>
            <Link className="account-primary" to="/account">{translatePage("Войти в аккаунт")}</Link>
          </div>
        ) : (
          <form onSubmit={submit}>
            <PasswordField racer name="new-password" label={translatePage("Новый пароль")} autoComplete="new-password" disabled={busy} minLength={15} maxLength={128} required value={password} aria-describedby="reset-password-hint" onChange={e => setPassword(e.target.value)} />
            <PasswordField name="password-confirmation" label={translatePage("Повторите новый пароль")} autoComplete="new-password" disabled={busy} minLength={15} maxLength={128} required value={confirmation} aria-invalid={Boolean(confirmation && password !== confirmation)} aria-describedby={confirmation && password !== confirmation ? 'password-mismatch' : undefined} onChange={e => setConfirmation(e.target.value)} />
            {confirmation && password !== confirmation && <p id="password-mismatch" role="status">{translatePage("Пароли не совпадают. Повторите новый пароль.")}</p>}
            <p className="account-hint" id="reset-password-hint">{translatePage("От 15 до 128 символов. Используйте уникальную длинную фразу; можно с пробелами и кириллицей.")}</p>
            <button className="account-primary" disabled={busy || password !== confirmation}>{busy ? translatePage("Сохраняем…") : translatePage("Сохранить новый пароль")}</button>
          </form>
        )}
        {error && <div className="account-notice error" role="alert">{translatePage(error)}</div>}
      </section>
    </main>
  );
}
