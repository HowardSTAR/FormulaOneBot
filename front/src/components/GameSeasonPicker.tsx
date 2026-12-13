import { useLanguage } from "../helpers/language";
import type { GameSeason } from "../hooks/useGameStandings";

type Props = {
  board: Partial<GameSeason>;
  season?: number;
  onChange: (year?: number) => void;
};

export function GameSeasonPicker({ board, season, onChange }: Props) {
  const { t } = useLanguage();
  if (!board.seasons?.length) return null;
  if (board.seasons.length === 1) return <div className="game-season">{t("Сезон")} {board.season}</div>;
  return (
    <label className="game-season">
      {t("Сезон")}
      <select name="season" value={season ?? board.current_season} onChange={event => {
        const year = Number(event.target.value);
        onChange(year === board.current_season ? undefined : year);
      }}>
        {board.seasons.map(year => <option key={year} value={year}>{year}</option>)}
      </select>
      {season && <span>{t("Сезон завершён")}</span>}
    </label>
  );
}
