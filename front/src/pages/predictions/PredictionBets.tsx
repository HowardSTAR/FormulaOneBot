import { useRef, useState, useEffect } from 'react';
import { useLanguage } from '../../helpers/language';
import { Token } from '../../components/CoinRules';
import { HomeIcon } from '../index/HomeIcon';
import {
  marketNames,
  oddsText,
  payout,
  sum,
  limit,
  type Betting,
  type Bets,
  type Tickets,
  type Wager,
} from './betting';
import './prediction-bets.css';

function useBetDialog() {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dismiss = (e: Event) => {
      if (ref.current?.open) {
        e.preventDefault();
        ref.current.close();
      }
    };
    document.addEventListener('turbotears-back', dismiss);
    return () => document.removeEventListener('turbotears-back', dismiss);
  }, []);
  return ref;
}
type Props = { book: Betting; bets: Bets; change: (field: string, value?: Wager) => void };
function choiceName(field: string, code: string, t: (key: string) => string) {
  return field === 'safety_car' ? t(code === '1' ? 'Да' : 'Нет') : code;
}

export function Stake({
  book,
  bets,
  change,
  field,
  choice,
  price,
  name,
}: Props & { field: string; choice: string; price?: number; name: string }) {
  const { t, locale } = useLanguage();
  const dialog = useBetDialog();
  const old = book.saved[field];
  const entry = bets[field];
  const [amount, setAmount] = useState('');
  if (old) return <span className="tt-fixed">✓ {old.stake} TT</span>;
  if (!price || !choice || !book.active) return null;
  const available = Math.min(book.maximum, limit(book, bets) + (entry?.stake ?? 0));
  const stake = Number(amount);
  const valid = Number.isSafeInteger(stake) && stake >= book.minimum && stake <= available;
  const bet = { stake, odds: price, choice };
  const finish = (v?: Wager) => {
    change(field, v);
    dialog.current?.close();
  };
  return (
    <>
      <button
        type="button"
        className="tt-stake"
        data-placed={!!entry}
        aria-label={t('Ставка') + ' · ' + t(marketNames[field]) + ' · ' + (entry?.stake || 0) + ' TT Coins'}
        onClick={() => {
          setAmount(entry ? String(entry.stake) : '');
          dialog.current?.showModal();
        }}
      >
        {entry ? entry.stake : '+'} <span>TT</span>
      </button>
      <dialog ref={dialog} className="tt-bet-dialog" aria-label={t(marketNames[field])}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) finish(bet);
          }}
        >
          <div className="tt-bet-row">
            <h3>{t(marketNames[field])}</h3>
            <button type="button" aria-label={t('Закрыть')} onClick={() => dialog.current?.close()}>
              ×
            </button>
          </div>
          <div className="tt-bet-row">
            <strong>{name}</strong>
            <b>{oddsText(price, locale)}</b>
          </div>
          <label>
            {t('Ставка в TT Coins')}
            <input
              type="number"
              step={1}
              min={book.minimum}
              max={Math.max(available, 0)}
              required
              inputMode="numeric"
              name="stake"
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
            />
          </label>
          <small>
            {available >= book.minimum
              ? t('Доступно от {{0}} до {{1}} TT Coins', [book.minimum, available])
              : t('Недостаточно TT Coins или исчерпан лимит')}
          </small>
          <div className="tt-bet-row">
            {Array.from(new Set([book.minimum, 5, 10, 20, 50]))
              .filter((n) => n >= book.minimum && n <= available)
              .map((n) => (
                <button type="button" key={n} aria-pressed={stake === n} onClick={() => setAmount(String(n))}>
                  {n}
                </button>
              ))}
          </div>
          <div className="tt-bet-row" aria-live="polite">
            {t('Выплата при попадании')}
            <strong>{valid ? payout(bet) : 0} TT Coins</strong>
          </div>
          <small>{t('Выплата включает ставку. Дробная часть округляется вниз.')}</small>
          {field === 'contest' && (
            <small>{t('Коэффициент конкурса уточнится при закрытии прогнозов.')}</small>
          )}
          <button className="tt-accept" disabled={!valid}>
            {t('Добавить в прогноз')}
          </button>
          <button type="button" onClick={() => finish()}>
            {t('Без ставки')}
          </button>
        </form>
      </dialog>
    </>
  );
}

export function ContestBet(props: Props) {
  const { book, bets, change } = props;
  const { t, locale } = useLanguage();
  const [choice, select] = useState(bets.contest?.choice || '');
  const person = book.participants.find((p) => p.id === choice);
  if (!book.markets.includes('contest') || book.saved.contest) return null;
  return (
    <section className="tt-contest">
      <h3>
        <HomeIcon name="trophy" />
        {t('Кто выиграет конкурс прогнозов на этапе?')}
      </h3>
      {book.participants.length ? (
        <>
          <p>
            {t(
              'При равных баллах победит тот, кто раньше сохранил прогноз. Коэффициент уточнится при закрытии приёма.',
            )}
          </p>
          <div className="tt-bet-row">
            <select
              aria-label={t('Участник конкурса')}
              value={choice}
              onChange={(e) => {
                select(e.target.value);
                change('contest');
              }}
            >
              <option value="">{t('Выберите участника')}</option>
              {book.participants.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} · {oddsText(p.odds, locale)}
                </option>
              ))}
            </select>
            {person && (
              <Stake {...props} field="contest" name={person.name} choice={choice} price={person.odds} />
            )}
          </div>
        </>
      ) : (
        <p>{t('Здесь появятся участники, которые отправят прогноз на этап.')}</p>
      )}
    </section>
  );
}

export function Receipt({ saved }: { saved?: Tickets }) {
  const { t, locale } = useLanguage();
  const states = { won: 'Выигрыш', lost: 'Не сыграла', refund: 'Возврат', pending: 'Принята' };
  if (!saved || !Object.keys(saved).length) return null;
  return (
    <details className="tt-receipt">
      <summary>
        {t('Мои ставки')} · {sum(saved)} TT Coins
      </summary>
      {Object.entries(saved).map(([field, b]) => (
        <div className="tt-bet-row" key={field}>
          <span>
            {t(marketNames[field])} · {b.name || choiceName(field, b.choice, t)}
          </span>
          <span>
            {b.stake} {oddsText(b.odds, locale)}
            {b.locked ? '' : '*'} · {t(states[b.status])}
            {b.paid ? ' +' + b.paid + ' TT' : ''}
          </span>
        </div>
      ))}
      {saved.contest && !saved.contest.locked && (
        <small>* {t('Коэффициент конкурса уточнится при закрытии прогнозов.')}</small>
      )}
    </details>
  );
}

export function BetHeader({ book, refresh, busy }: { book: Betting; refresh: () => void; busy: boolean }) {
  const { t } = useLanguage();
  return (
    <>
      <Receipt saved={book.saved} />
      {book.active && (
        <div className="tt-bet-intro">
          <div className="tt-bet-row">
            <h3>{t('Ставки по желанию')}</h3>
            <Token value={book.balance} />
            <button type="button" disabled={busy} onClick={refresh}>
              {t('Обновить коэффициенты')}
            </button>
          </div>
          <p>
            {t('Выберите пилота и нажмите «+ TT», чтобы добавить ставку.')}{' '}
            {t('На один исход от {{0}} до {{1}} TT Coins. Лимит этапа {{2}}.', [
              book.minimum,
              book.maximum,
              book.per_round,
            ])}
          </p>
          {!Object.keys(book.prices).length && book.markets.some((k) => k !== 'contest') && (
            <p>{t('Коэффициенты пилотов пока недоступны. Можно отправить прогноз без ставок.')}</p>
          )}
        </div>
      )}
    </>
  );
}

export function BetReview({
  book,
  bets,
  clear,
  submit,
  disabled,
}: {
  book: Betting;
  bets: Bets;
  clear: () => void;
  submit: () => void;
  disabled: boolean;
}) {
  const { t, locale } = useLanguage();
  const ref = useBetDialog();
  const valid =
    limit(book, bets) >= 0 &&
    Object.values(bets).every((b) => b.stake >= book.minimum && b.stake <= book.maximum);
  const total = sum(bets);
  return (
    <div className="tt-bet-footer">
      <div>
        <strong>
          {t('Новые ставки')} · {total} TT Coins
        </strong>
        <p>
          {t('Выплата до {{0}} TT Coins', [sum(bets, payout)])}
          {bets.contest ? '*' : ''}
        </p>
        {bets.contest && <small>* {t('Коэффициент конкурса уточнится при закрытии прогнозов.')}</small>}
        {!valid && <p role="alert">{t('Проверьте баланс и лимиты ставок.')}</p>}
      </div>
      <button type="button" className="tt-unbet" onClick={clear}>
        {t('Убрать новые ставки')}
      </button>
      <button type="button" disabled={disabled || !valid} onClick={() => ref.current?.showModal()}>
        {t('Проверить ставки')}
      </button>
      <dialog className="tt-bet-dialog" ref={ref} aria-label={t('Проверить ставки')}>
        <div>
          <h3>{t('Проверить ставки')}</h3>
          {Object.entries(bets).map(([field, b]) => (
            <div className="tt-bet-row" key={field}>
              <span>
                {t(marketNames[field])} ·{' '}
                {field === 'contest'
                  ? book.participants.find((p) => p.id === b.choice)?.name
                  : choiceName(field, b.choice, t)}
              </span>
              <b>
                {b.stake} {oddsText(b.odds, locale)} → {payout(b)} TT
              </b>
            </div>
          ))}
          <small>
            {t(
              'Только точные попадания. Выплата включает ставку. После подтверждения изменить этот выбор нельзя.',
            )}
          </small>
          {bets.contest && <small>{t('Коэффициент конкурса уточнится при закрытии прогнозов.')}</small>}
          <div className="tt-bet-row">
            {t('Останется')}
            <strong>{book.balance - total} TT Coins</strong>
          </div>
          <button
            className="tt-accept"
            type="button"
            disabled={disabled || !valid}
            onClick={() => {
              ref.current?.close();
              submit();
            }}
          >
            {t('Подтвердить и списать {{0}} TT Coins', [total])}
          </button>
          <button type="button" onClick={() => ref.current?.close()}>
            {t('Назад')}
          </button>
        </div>
      </dialog>
    </div>
  );
}
