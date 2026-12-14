import { useEffect, useRef, useState } from 'react';
import { useLanguage } from '../helpers/language';
import { apiRequest } from '../helpers/api';
import { categories, rarities, type Item, type Catalog, type Cosmetics } from './cosmetics';
import { ProductArt } from './ProductArt';
import { Token } from './CoinRules';
import type { Avatar } from '../pages/profile/avatar';

export default function Shop({
  avatar,
  gear,
  onChange,
}: {
  avatar: Avatar;
  gear?: Cosmetics;
  onChange: (style: Cosmetics) => void;
}) {
  const { t, language } = useLanguage();
  const [data, set] = useState<Catalog>();
  const [error, fail] = useState('');
  const [owned, inventory] = useState(false);
  const [filter, choose] = useState(''),
    [rarity, level] = useState('');
  const [selected, preview] = useState<Item>();
  const panel = useRef<HTMLFieldSetElement>(null);
  const last = useRef<number | null>(null);
  useEffect(() => {
    if (selected) {
      last.current = selected.id;
      panel.current?.querySelector<HTMLElement>('.tt-preview')?.focus();
    } else if (last.current !== null) {
      panel.current?.querySelector<HTMLElement>('[data-item="' + last.current + '"]')?.focus();
      last.current = null;
    }
  }, [selected]);
  const [busy, wait] = useState(false);
  const [version, refresh] = useState(0);
  const title = (i: Item) => (language === 'en' ? i.english : i.name);
  useEffect(() => {
    let active = true;
    void apiRequest<Catalog>('/api/hub/shop')
      .then((data) => {
        if (active) {
          set(data);
          fail('');
        }
      })
      .catch(() => {
        if (active) fail('Ошибка загрузки');
      });
    return () => {
      active = false;
    };
  }, [version]);
  async function apply(item: Item) {
    if (busy) return;
    wait(true);
    try {
      const result = await apiRequest<Catalog>(
        '/api/hub/shop',
        {
          item: item.id,
          version: item.version,
          nonce: crypto.randomUUID(),
          action: !item.owned ? 'buy' : item.equipped ? 'remove' : 'equip',
        },
        'POST',
      );
      set(result);
      fail('');
      preview(undefined);
      inventory(true);
      choose('');
      level('');
      const equipped: Cosmetics = Object.fromEntries(
        result.items.filter((i) => i.equipped).map((i) => [i.category, i]),
      );
      window.dispatchEvent(
        new CustomEvent('tt-equipment', {
          detail: { theme: equipped.theme?.color, livery: equipped.livery?.color },
        }),
      );
      onChange(equipped);
    } catch {
      fail('Проверьте баланс и доступность предмета.');
    } finally {
      wait(false);
    }
  }
  const items = data?.items.filter(
    (i) => (!owned || i.owned) && (!filter || filter === i.category) && (!rarity || rarity === i.rarity),
  );
  const captions = {
    theme: 'Тема',
    livery: 'Болид',
    helmet: 'Шлем',
    suit: 'Комбинезон',
    frame: 'Рамка',
    title: 'Титул',
    background: 'Фон',
    highlight: 'Рейтинг',
  };
  const scope = (item: Item) =>
    item.category === 'theme' || item.category === 'livery' ? 'Только для вас' : 'Видно другим';
  const position = (item: Item) =>
    item.category === 'theme'
      ? 'На всех экранах приложения'
      : item.category === 'livery'
        ? 'В гонке Emerald Loop'
        : item.category === 'highlight'
          ? 'В таблице прогнозов'
          : 'В профиле и рейтинге';
  return (
    <>
      {error && (
        <p role="alert">
          {t(error)}{' '}
          <button
            onClick={() => {
              preview(undefined);
              refresh(version + 1);
            }}
          >
            {t('Обновить')}
          </button>
        </p>
      )}
      {!data && !error && <p role="status">{t('Загрузка…')}</p>}
      {data && (
        <fieldset className="tt-shop" ref={panel} disabled={busy} aria-label={t('Магазин')}>
          {selected ? (
            <>
              <div
                className="tt-preview"
                tabIndex={-1}
                role="group"
                aria-label={t('Предпросмотр') + ' · ' + title(selected)}
              >
                <ProductArt avatar={avatar} gear={gear} item={selected} />
                <div className="tt-preview-copy">
                  <strong>{title(selected)}</strong>
                  <small>
                    {t(categories[selected.category])} · {t(rarities[selected.rarity])}
                  </small>
                  <span>
                    {t(position(selected))} · {t(scope(selected))}
                  </span>
                  <Token value={data.balance} />
                </div>
              </div>
              <div className="tt-row">
                <button onClick={() => preview(undefined)}>{t('Назад')}</button>
                <button
                  className="tt-primary"
                  disabled={!selected.owned && data.balance < selected.price}
                  onClick={() => void apply(selected)}
                >
                  {selected.owned
                    ? t(selected.equipped ? 'Снять' : 'Надеть')
                    : data.balance < selected.price
                      ? t('Не хватает {{0}} TT Coins', [selected.price - data.balance])
                      : t('Купить за {{0}} TT Coins', [selected.price])}
                </button>
              </div>
            </>
          ) : (
            <>
              <div className="tt-row tt-shop-tabs">
                <button aria-pressed={!owned} onClick={() => inventory(false)}>
                  {t('Магазин')}
                </button>
                <button aria-pressed={owned} onClick={() => inventory(true)}>
                  {t('Инвентарь')}
                </button>
              </div>
              <div className="tt-shop-filters">
                <select aria-label={t('Категория')} value={filter} onChange={(e) => choose(e.target.value)}>
                  <option value="">{t('Все категории')}</option>
                  {Object.entries(categories).map(([v, k]) => (
                    <option key={v} value={v}>
                      {t(k)}
                    </option>
                  ))}
                </select>
                <select aria-label={t('Редкость')} value={rarity} onChange={(e) => level(e.target.value)}>
                  <option value="">{t('Редкость')}</option>
                  {Object.entries(rarities).map(([v, k]) => (
                    <option value={v} key={v}>
                      {t(k)}
                    </option>
                  ))}
                </select>
              </div>
              <div className="tt-shelf">
                {items?.map((item) => (
                  <button
                    type="button"
                    key={item.id}
                    className="tt-item"
                    data-item={item.id}
                    onClick={() => preview(item)}
                  >
                    <ProductArt item={item} avatar={avatar} gear={gear} />
                    <strong>{title(item)}</strong>
                    <small>
                      {t(captions[item.category])} · {t(rarities[item.rarity])}
                    </small>
                    <span className="tt-price">
                      {item.equipped ? (
                        t('Надето')
                      ) : item.owned ? (
                        t('В инвентаре')
                      ) : (
                        <Token value={item.price} />
                      )}
                    </span>
                  </button>
                ))}
              </div>
              {!items?.length && <p>{t('Предметов нет')}</p>}
            </>
          )}
        </fieldset>
      )}
    </>
  );
}
