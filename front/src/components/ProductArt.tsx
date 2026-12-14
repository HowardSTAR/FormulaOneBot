import type { CSSProperties } from 'react';
import { useLanguage } from '../helpers/language';
import AvatarPortrait from '../pages/profile/AvatarPortrait';
import type { Avatar } from '../pages/profile/avatar';
import { paint, type Item, type Cosmetics } from './cosmetics';

export function ProductArt({ item, avatar, gear }: { item: Item; avatar: Avatar; gear?: Cosmetics }) {
  const { language } = useLanguage();
  const { category, color } = item;
  const outfit = { ...gear, [category]: item };
  const name = language === 'en' ? item.english : item.name;
  const portrait = <AvatarPortrait avatar={avatar} gear={outfit} />;
  return (
    <span
      aria-hidden="true"
      className={'tt-art tt-art-' + category}
      style={{ '--sample': color } as CSSProperties}
    >
      {category === 'theme' ? (
        <svg viewBox="0 0 124 78">
          <rect x="1" y="1" width="122" height="76" rx="12" fill="var(--design-bg)" stroke="currentColor" />
          <path stroke="currentColor" strokeWidth="4" strokeLinecap="round" d="M12 14h21m56 48h22" />
          <path stroke="var(--design-muted)" strokeWidth="3" strokeLinecap="round" d="M12 29h32m-32 8h20" />
          <rect x="10" y="51" width="50" height="16" rx="8" fill="currentColor" />
          <path
            stroke="currentColor"
            strokeWidth="4"
            fill="none"
            strokeLinejoin="round"
            d="M73 36l-9-16q-2-5 5-5h36q6 0 3 6l-9 10h-9l-8 12q-4 5-9-7Z"
          />
        </svg>
      ) : category === 'livery' ? (
        <svg viewBox="0 0 144 78">
          <g fill="#101217" stroke="#525762" strokeWidth="1.5">
            {[23, 99].map((x) => (
              <g key={x}>
                <rect x={x} y="5" width="23" height="17" rx="5" />
                <rect x={x} y="56" width="23" height="17" rx="5" />
              </g>
            ))}
            <path d="M11 13h8v52h-8zM128 10h9v58h-9zM32 21h5v36h-5zM107 21h5v36h-5z" />
          </g>
          <path
            fill="currentColor"
            d="M11 16h8v13l44-6h20l14 9 31 4V14h7v50h-7V42l-31 4-14 9H63l-44-6v13h-8Z"
          />
          <path d="m19 39 53-7 54 7-54 7Z" fill="#141922" />
          <path d="M45 31l23-5h14l13 8m-50 13 23 5h14l13-8" stroke="#fff" strokeWidth="2" fill="none" />
          <circle cx="80" cy="39" r="5" fill="#dbedff" />
        </svg>
      ) : category === 'highlight' ? (
        <span className="tt-row-sample">
          <i />
          {portrait}
          <b>TT</b>
          <i />
        </span>
      ) : category === 'title' ? (
        <span className="tt-sample-title">
          <i />
          {name}
        </span>
      ) : (
        <span className="tt-sample-profile" style={paint({ background: outfit.background })}>
          <span style={paint({ frame: outfit.frame })}>{portrait}</span>
        </span>
      )}
    </span>
  );
}
