import { useEffect, useState } from 'react';
import { useLanguage } from '../helpers/language';
import { apiRequest } from '../helpers/api';
import { categories, rarities, paint, type Item, type Catalog, type Cosmetics } from './cosmetics';
import { avatarUrl, type Avatar } from '../pages/profile/avatar';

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
      onChange(Object.fromEntries(result.items.filter((i) => i.equipped).map((i) => [i.category, i])));
    } catch {
      fail('Проверьте баланс и доступность предмета.');
    } finally {
      wait(false);
    }
  }
  const items = data?.items.filter(
    (i) => (!owned || i.owned) && (!filter || filter === i.category) && (!rarity || rarity === i.rarity),
  );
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
        <fieldset disabled={busy}>
          {selected ? (
            <>
              <div className="tt-preview" style={paint({ ...gear, [selected.category]: selected })}>
                <img src={avatarUrl(avatar)} width={88} height={88} alt="" />
                <strong>{title(selected)}</strong>
              </div>
              <small>
                {t(categories[selected.category])} · {t(rarities[selected.rarity])}
              </small>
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
              <div className="tt-row">
                <button aria-pressed={!owned} onClick={() => inventory(false)}>
                  {t('Магазин')}
                </button>
                <button aria-pressed={owned} onClick={() => inventory(true)}>
                  {t('Инвентарь')}
                </button>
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
              <div className="tt-policy">
                {items?.map((item) => (
                  <button key={item.id} className="tt-item" onClick={() => preview(item)}>
                    <span style={paint({ [item.category]: item })}>
                      {item.category === 'frame' ? (
                        <img src={avatarUrl(avatar)} width="40" height="40" alt="" />
                      ) : item.category === 'title' ? (
                        'TT'
                      ) : (
                        ''
                      )}
                    </span>
                    <strong>{title(item)}</strong>
                    <small>
                      {t(categories[item.category])} · {t(rarities[item.rarity])}
                    </small>
                    {item.equipped ? t('Надето') : item.owned ? t('В инвентаре') : item.price + ' TT'}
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
