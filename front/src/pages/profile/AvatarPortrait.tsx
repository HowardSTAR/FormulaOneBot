import type { Cosmetics } from '../../components/cosmetics';
import { memo } from 'react';
import type { Avatar } from './avatar';
import { avatarSprites, avatarVariants } from './avatarSprites';

// The same modular layers are used by the profile, shop and standings.
function rotate(hex: string, base: number) {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const hue = (Math.atan2(Math.sqrt(3) * (g - b), 2 * r - g - b) * 180) / Math.PI;
  return 'hue-rotate(' + (hue - base) + 'deg) saturate(1.35)';
}

/** Static, shared backgrounds: no image requests, effects or animations per choice. */
export default memo(
  function AvatarPortrait({ avatar, gear, alt = '' }: { avatar: Avatar; gear?: Cosmetics; alt?: string }) {
    return (
      <span
        className="avatar-image avatar-portrait"
        role={alt ? 'img' : undefined}
        aria-label={alt || undefined}
        aria-hidden={alt ? undefined : true}
        data-helmet={avatar.helmet}
        data-suit={avatar.suit}
        data-background={avatar.background}
      >
        {(['background', 'suit', 'helmet'] as const).map((part) => {
          const variants = avatarVariants[part];
          const item = part === 'background' ? undefined : gear?.[part];
          const stripe = item?.rarity === 'epic' || item?.rarity === 'legendary';
          const index = item
            ? stripe
              ? part === 'helmet'
                ? 1
                : 2
              : 0
            : Math.max(0, variants.indexOf(avatar[part]));
          return (
            <span
              key={part}
              className={`avatar-portrait-${part}`}
              style={{
                filter: item ? rotate(item.color, stripe ? (part === 'helmet' ? 228 : 152) : 0) : undefined,
                backgroundImage: `url("${avatarSprites[part]}")`,
                backgroundSize: `${variants.length * 100}% 100%`,
                backgroundPosition: `${(index * 100) / (variants.length - 1)}% 0`,
              }}
            />
          );
        })}
      </span>
    );
  },
  (previous, next) =>
    previous.alt === next.alt &&
    previous.gear === next.gear &&
    previous.avatar.helmet === next.avatar.helmet &&
    previous.avatar.suit === next.avatar.suit &&
    previous.avatar.background === next.avatar.background,
);
