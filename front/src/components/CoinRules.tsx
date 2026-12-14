import { useLanguage } from '../helpers/language';
import type { Policy, Award } from './coins';
import './coins.css';

export function Token({ value }: { value: number }) {
  return (
    <span className="tt-token">
      <svg viewBox="0 0 36 36" width="32" height="32" aria-hidden="true">
        <path d="M10 2h16l8 9v14l-8 9H10l-8-9V11z" fill="#ecaa3d" stroke="#764113" strokeWidth="2" />
        <path d="M11 5h14l6 7H5z" fill="#ffe89c" />
        <path fill="#322321" d="M7 11h11l-1 4h-3l-3 10H7l3-10H6zm13 0h11l-1 4h-4l-3 10h-4l3-10h-3z" />
      </svg>
      {value} TT Coins
    </span>
  );
}

export function CoinRules({ rules, award }: { rules: Policy; award?: Award }) {
  const { t } = useLanguage();
  return (
    <details className="tt-rules">
      <summary>
        {award ? (
          <Token value={award.amount} />
        ) : (
          t('Быстрый старт') + ' · +' + rules.early + (rules.early === 1 ? ' TT Coin' : ' TT Coins')
        )}
      </summary>
      {award && <strong>{award.first ? t('Быстрый старт') + ' · ' + award.first : t('Бонус не начислен')}</strong>}
      <p>
        {t('TT Coins за места с 1-го по 10-е после Гран-при')} · {rules.places.join(' / ')}
      </p>
      <p>
        {t(
          'Первый полный прогноз даёт +{{0}} TT Coins только при финише в топ-10. Бонус не переходит дальше. В спринт-уик-энд заполните и спринт до его закрытия. Считаем время последней правки, повторное сохранение его не меняет.',
          [rules.early],
        )}
      </p>
      <p>{t('При равенстве баллов для выплат важны время сохранения и имя. Валюта не меняет зачёт.')}</p>
    </details>
  );
}
