import type { ComponentProps } from 'react';
import google from '../../assets/auth-providers/google.png';
import telegram from '../../assets/auth-providers/telegram.png';
import yandex from '../../assets/auth-providers/yandex.png';
import type { Provider } from './providers';
import './provider-button.css';

const marks: Partial<Record<Provider, string>> = { google, telegram, yandex };

export function ProviderMark({ provider }: { provider: Provider }) {
  const src = marks[provider];
  return src ? <img className="provider-mark" src={src} width={24} height={24} alt="" aria-hidden="true" /> : null;
}

type Props = Omit<ComponentProps<'button'>, 'type' | 'className'> & { provider: Provider };

export default function ProviderButton({ provider, children, ...props }: Props) {
  return <button {...props} type="button" className="provider-button" data-provider={provider}>
    <ProviderMark provider={provider} />
    <span className="provider-button-label">{children}</span>
  </button>;
}
