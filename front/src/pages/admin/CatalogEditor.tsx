import { useEffect, useState } from 'react';
import { useLanguage } from '../../helpers/language';
import { apiRequest } from '../../helpers/api';
import { categories, rarities, type Catalog } from '../../components/cosmetics';

function inputTime(value?: number | null) {
  if (!value) return '';
  const date = new Date(value * 1000);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
export default function CatalogEditor() {
  const { t, language } = useLanguage();
  const [data, set] = useState<Catalog>();
  const [id, select] = useState(0);
  const item = data?.items.find((i) => i.id === id);
  const [busy, lock] = useState(false),
    [status, show] = useState('');
  useEffect(() => {
    void apiRequest<Catalog>('/api/hub/catalog')
      .then(set)
      .catch(() => show('Ошибка загрузки'));
  }, []);
  async function save(form: HTMLFormElement) {
    const values = new FormData(form);
    const timestamp = (k: string) => (values.get(k) ? Date.parse(String(values.get(k))) / 1000 : null);
    lock(true);
    try {
      const result = await apiRequest<Catalog>(
        '/api/hub/catalog',
        {
          ...Object.fromEntries(values),
          id,
          version: item?.version || 0,
          price: Number(values.get('price')),
          category: item?.category || values.get('category'),
          active: values.has('active'),
          start: timestamp('start'),
          end: timestamp('end'),
        },
        'POST',
      );
      set(result);
      show('Сохранено');
      select(0);
      form.reset();
    } catch {
      show('Не удалось сохранить. Обновите данные.');
    } finally {
      lock(false);
    }
  }
  return (
    <details>
      <summary>{t('Магазин')}</summary>
      {data && (
        <form
          key={id}
          onSubmit={(e) => {
            e.preventDefault();
            void save(e.currentTarget);
          }}
        >
          <label>
            {t('Предмет')}
            <select
              value={id}
              disabled={busy}
              onChange={(e) => {
                show('');
                select(Number(e.target.value));
              }}
            >
              <option value="0">{t('Добавить предмет')}</option>
              {data.items.map((i) => (
                <option value={i.id} key={i.id}>
                  {language === 'en' ? i.english : i.name}
                </option>
              ))}
            </select>
          </label>
          <div className="tt-policy">
            <label>
              RU
              <input required name="name" minLength={2} maxLength={40} defaultValue={item?.name} />
            </label>
            <label>
              EN
              <input required name="english" minLength={2} maxLength={40} defaultValue={item?.english} />
            </label>
            <label>
              {t('Категория')}
              <select name="category" disabled={!!item} defaultValue={item?.category}>
                {Object.entries(categories).map(([key, v]) => (
                  <option key={key} value={key}>
                    {t(v)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              {t('Редкость')}
              <select name="rarity" defaultValue={item?.rarity}>
                {Object.entries(rarities).map(([key, v]) => (
                  <option key={key} value={key}>
                    {t(v)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              TT Coins
              <input type="number" min={1} required name="price" defaultValue={item?.price} />
            </label>
            <label>
              {t('Цвет')}
              <input type="color" name="color" defaultValue={item?.color} />
            </label>
            <label>
              {t('Начало продажи')}
              <input type="datetime-local" name="start" defaultValue={inputTime(item?.start)} />
            </label>
            <label>
              {t('Конец продажи')}
              <input type="datetime-local" name="end" defaultValue={inputTime(item?.end)} />
            </label>
          </div>
          <label className="tt-row">
            <input type="checkbox" name="active" defaultChecked={item ? !!item.active : true} />
            {t('В продаже')}
          </label>
          <button disabled={busy}>{t('Сохранить')}</button>
        </form>
      )}
      {status && <p role="status">{t(status)}</p>}
    </details>
  );
}
