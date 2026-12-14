export const categories = {
  frame: 'Рамки',
  title: 'Титулы',
  background: 'Фоны',
  theme: 'Темы приложения',
  livery: 'Раскраски болида',
  helmet: 'Шлемы',
  suit: 'Комбинезоны',
  highlight: 'Выделение в рейтинге',
};
export const rarities = {
  common: 'Обычный',
  rare: 'Редкий',
  epic: 'Эпический',
  legendary: 'Легендарный',
  limited: 'Лимитированный',
};
export type Design = { rarity?: keyof typeof rarities; name: string; english: string; color: string };
export type Cosmetics = Partial<Record<keyof typeof categories, Design>>;
export type Item = Design & {
  id: number;
  category: keyof typeof categories;
  rarity: keyof typeof rarities;
  price: number;
  version: number;
  active: boolean;
  start: number | null;
  end: number | null;
  owned: boolean;
  equipped: boolean;
};
export type Catalog = { items: Item[]; balance: number };
export function paint(gear?: Cosmetics) {
  const background = gear?.background?.color;
  return {
    ...(gear?.frame ? { outline: '3px solid ' + gear.frame.color, outlineOffset: '2px' } : {}),
    ...(background
      ? {
          backgroundImage: `repeating-linear-gradient(120deg,transparent 0 15px,${background}33 15px 20px),linear-gradient(120deg,${background}40,transparent)`,
        }
      : {}),
  };
}
