import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ApiError, apiRequest } from '../../helpers/api';
import { hasTelegramAuth } from '../../helpers/auth';
import { useLanguage } from '../../helpers/language';
import { openExternalLink } from '../../helpers/telegram';
import './sign-in-methods.css';

import ProviderButton, { ProviderMark } from './ProviderButton';
import { providerNames, type Provider } from './providers';

type Methods = {
  providers: Provider[];
  connected: Provider[];
  email: boolean;
  verified: boolean;
  telegram: boolean;
  pending: Provider | null;
};

export default function SignInMethods({ dirty = false, source = 'account' }: { dirty?: boolean; source?: 'account' | 'settings' }) {
  const { language } = useLanguage();
  const en = language === 'en';
  const mini = hasTelegramAuth();
  const [params, setParams] = useSearchParams();
  const [result, setResult] = useState(() => params.get('link'));
  const [methods, setMethods] = useState<Methods>();
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [url, setUrl] = useState('');
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const name = (id: Provider) => id === 'yandex' && en ? 'Yandex' : providerNames[id];
  const pending = mini ? methods?.pending : null;
  const conflict = en ? 'This sign-in method is already linked. No accounts were changed.'
    : 'Этот способ входа уже привязан. Данные обоих профилей сохранены.';
  const failed = en ? 'Could not connect the service. Try again.' : 'Не удалось подключить сервис. Попробуйте ещё раз.';

  useEffect(() => {
    if (!params.has('link')) return;
    const next = new URLSearchParams(params);
    next.delete('link');
    setParams(next, { replace: true });
  }, [params, setParams]);

  useEffect(() => {
    let active = true;
    apiRequest<Methods>('/api/auth/oauth/methods').then(data => {
      if (active) setMethods(data);
    }).catch(() => {
      if (active) setError(en ? 'Unable to load sign-in methods.' : 'Не удалось загрузить способы входа.');
    });
    return () => { active = false; };
  }, [retry, en]);

  async function connect(id: Provider) {
    setBusy(true);
    setResult(null);
    setError('');
    try {
      const flow = await apiRequest<{ external: boolean; url: string }>('/api/auth/oauth/' + id + '/link?source=' + source, {}, 'POST');
      if (flow.external) {
        setMethods(current => current && { ...current, pending: id });
        setCode('');
        setUrl(flow.url);
      } else {
        window.location.assign(flow.url);
      }
    } catch (reason) {
      setError(reason instanceof ApiError && reason.status === 409 ? conflict : failed);
    } finally { setBusy(false); }
  }

  async function confirm() {
    if (!pending) return;
    setBusy(true);
    setError('');
    try {
      await apiRequest('/api/auth/oauth/' + pending + '/confirm', { code }, 'POST');
      setMethods(current => current && { ...current, pending: null, connected: [...current.connected, pending] });
      setResult('success');
      setCode('');
      setUrl('');
    } catch (reason) {
      const status = reason instanceof ApiError ? reason.status : 0;
      if (status === 409) setError(conflict);
      else if (status === 429) setError(en ? 'Too many attempts. Try again later.' : 'Слишком много попыток. Попробуйте позже.');
      else if (status === 400) setError(en ? 'Invalid or expired code.' : 'Код неверный или устарел.');
      else setError(failed);
    } finally { setBusy(false); }
  }

  const verify = methods?.email && !methods.verified;
  return <section className="signin-methods" id="sign-in" aria-labelledby="signin-heading">
    <h2 id="signin-heading">{en ? 'Sign-in methods' : 'Способы входа'}</h2>
    <p>{en ? 'Use a linked service to access this profile and your predictions.' : 'Через подключённый сервис можно войти в этот же профиль со всеми прогнозами.'}</p>
    {result === 'success' && <p role="status">{en ? 'Service connected.' : 'Сервис подключён.'}</p>}
    {result === 'failed' && <p role="alert">{failed}</p>}
    {result === 'conflict' && <p role="alert">{conflict}</p>}
    {error && <p role="alert">{error}</p>}
    {!methods && (error ? <button type="button" onClick={() => { setError(''); setRetry(v => v + 1); }}>{en ? 'Retry' : 'Повторить'}</button>
      : <p role="status">{en ? 'Loading…' : 'Загружаем…'}</p>)}
    {methods && <>
      {verify && <p><Link to="/profile">{en ? 'Verify your email first' : 'Сначала подтвердите email в профиле'}</Link></p>}
      {dirty && <p>{en ? 'Save your settings before connecting.' : 'Перед подключением сохраните изменения настроек.'}</p>}
      {mini && methods.telegram && !methods.providers.includes('telegram') && <p>{en ? 'Signed in through Telegram Mini App.' : 'Вы вошли через Telegram Mini App.'}</p>}
      {methods.email && <div className="signin-row"><strong>Email</strong><span>{verify ? (en ? 'Unverified' : 'Не подтверждён') : (en ? 'Connected' : 'Подключён')}</span></div>}
      {methods.providers.map(id => <div key={id} className="signin-row">
        {methods.connected.includes(id) ? <>
          <strong className="signin-provider-name"><ProviderMark provider={id} />{name(id)}</strong>
          <span>{en ? 'Connected' : 'Подключён'}</span>
        </> : <ProviderButton provider={id} disabled={busy || dirty || verify}
          onClick={() => void connect(id)}>
          {(pending === id ? (en ? 'Reconnect ' : 'Повторить подключение ') : (en ? 'Connect ' : 'Подключить ')) + name(id)}
        </ProviderButton>}
      </div>)}
      {!methods.providers.length && <p>{en ? 'No additional services available right now.' : 'Сейчас нет доступных сервисов для подключения.'}</p>}
      {pending && <form onSubmit={event => { event.preventDefault(); void confirm(); }}>
        {url && <a className="signin-open" href={url} target="_blank" rel="noreferrer"
          onClick={event => { if (openExternalLink(url)) event.preventDefault(); }}>
          {en ? 'Open ' : 'Открыть '}{name(pending)} ↗</a>}
        <p>{en ? 'Sign in using your own account, then enter the code shown in your browser within 10 minutes.' :
          'Войдите в свой аккаунт в браузере и введите здесь полученный код. На подключение есть 10 минут.'}</p>
        <label>{en ? 'Code for ' : 'Код для подключения '}{name(pending)}
          <input required inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{8}" maxLength={8}
            value={code} onChange={event => setCode(event.target.value.replace(/\D/g, ''))} /></label>
        <button type="submit" disabled={busy || code.length !== 8}>{en ? 'Confirm' : 'Подтвердить'}</button>
      </form>}
      {methods.providers.length > 0 && <small><a href="https://db-ip.com/" target="_blank" rel="noreferrer">IP Geolocation by DB-IP</a></small>}
    </>}
  </section>;
}
