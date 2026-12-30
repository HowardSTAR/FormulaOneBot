export type DriverOption = {
  driverId?: string;
  imageUrl?: string;
  code: string;
  name: string;
  constructorId?: string;
  constructorName?: string;
  is_favorite?: boolean;
};

export type CompareSeries = {
  code: string;
  history: (number | null)[];
  race_wins: number;
  quali_wins: number;
  quali_samples?: number;
  total_points: number;
  average_points: number | null;
  race_samples?: number;
};

export type ColoredCompareSeries = CompareSeries & {
  color: string;
  name: string;
  teamName: string;
};

export const DRIVER_COLOR_PALETTE = [
  "#E10600",
  "#00D2BE",
  "#FF8700",
  "#64C4FF",
  "#FACC15",
  "#A855F7",
  "#22C55E",
  "#F43F5E",
  "#06B6D4",
  "#FB7185",
  "#8B5CF6",
  "#84CC16",
  "#F97316",
  "#14B8A6",
  "#EC4899",
  "#3B82F6",
  "#EAB308",
  "#10B981",
  "#C084FC",
  "#F87171",
  "#38BDF8",
  "#A3E635",
  "#F59E0B",
  "#2DD4BF",
] as const;

const TEAM_COLORS: Record<string, string> = {
  mclaren: "#FF8700",
  ferrari: "#E8002D",
  mercedes: "#00D2BE",
  redbull: "#3671C6",
  redbullracing: "#3671C6",
  astonmartin: "#229971",
  alpine: "#FF87BC",
  alpinef1team: "#FF87BC",
  williams: "#64C4FF",
  racingbulls: "#6692FF",
  rbf1team: "#6692FF",
  vcarb: "#6692FF",
  sauber: "#52E252",
  kicksauber: "#52E252",
  audi: "#F50537",
  haas: "#B6BABD",
  haasf1team: "#B6BABD",
  cadillac: "#C4A97D",
};

function normalizeTeamName(value?: string): string {
  return (value || "").toLowerCase().replace(/[^a-z0-9]/g, "");
}

function hexToRgb(hex: string): [number, number, number] {
  const normalized = hex.replace("#", "");
  return [
    Number.parseInt(normalized.slice(0, 2), 16),
    Number.parseInt(normalized.slice(2, 4), 16),
    Number.parseInt(normalized.slice(4, 6), 16),
  ];
}

function colorDistance(left: string, right: string): number {
  const [lr, lg, lb] = hexToRgb(left);
  const [rr, rg, rb] = hexToRgb(right);
  return Math.sqrt((lr - rr) ** 2 + (lg - rg) ** 2 + (lb - rb) ** 2);
}

function preferredTeamColor(driver: DriverOption): string | undefined {
  const normalized = normalizeTeamName(driver.constructorId || driver.constructorName);
  const exact = TEAM_COLORS[normalized];
  if (exact) return exact;
  const alias = Object.keys(TEAM_COLORS).find(
    (key) => normalized.includes(key) || key.includes(normalized)
  );
  return alias ? TEAM_COLORS[alias] : undefined;
}

export function assignDriverColors(drivers: DriverOption[]): Record<string, string> {
  const result: Record<string, string> = {};
  const used: string[] = [];

  drivers.forEach((driver, index) => {
    const preferred = preferredTeamColor(driver);
    const preferredIsDistinct =
      preferred && used.every((assigned) => colorDistance(preferred, assigned) >= 72);

    const fallback =
      DRIVER_COLOR_PALETTE.find(
        (candidate) =>
          !used.includes(candidate) &&
          used.every((assigned) => colorDistance(candidate, assigned) >= 72)
      ) ??
      DRIVER_COLOR_PALETTE.find((candidate) => !used.includes(candidate)) ??
      DRIVER_COLOR_PALETTE[index % DRIVER_COLOR_PALETTE.length];

    const color = preferredIsDistinct ? preferred : fallback;
    result[driver.code] = color;
    used.push(color);
  });

  return result;
}

export function rgbaFromHex(hex: string, alpha: number): string {
  const [red, green, blue] = hexToRgb(hex);
  return `rgba(${red}, ${green}, ${blue}, ${alpha})`;
}

/** Keep series distinguishable against the chart's semantic page background. */
export function chartSeriesColor(hex: string, dark: boolean): string {
  const luminance = (rgb: number[]) => rgb.map(value => {
    const channel = value / 255;
    return channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4;
  }).reduce((sum, channel, index) => sum + channel * [.2126, .7152, .0722][index], 0);
  const background = luminance(dark ? [20, 21, 24] : [245, 245, 247]);
  let rgb = hexToRgb(hex);
  for (let step = 0; step < 30; step++) {
    const value = luminance(rgb);
    if ((Math.max(value, background) + .05) / (Math.min(value, background) + .05) >= 3.1) break;
    rgb = rgb.map(channel => Math.round(dark ? channel + (255 - channel) * .08 : channel * .92)) as [number, number, number];
  }
  return `#${rgb.map(channel => channel.toString(16).padStart(2, '0')).join('')}`;
}

export type SeasonRace = { race: string; finish: number | null; points: number; started: boolean } | null;
export type SeasonMetric = 'wins' | 'podiums' | 'points';

export function seasonProgress(races: SeasonRace[], metric: SeasonMetric, percent: boolean) {
  let total = 0;
  let starts = 0;
  return races.map(race => {
    if (metric === 'points') {
      total += race?.points ?? 0;
      return total;
    }
    if (race?.started) {
      starts++;
      if (race.finish !== null && race.finish <= (metric === 'wins' ? 1 : 3)) total++;
    }
    return percent ? (starts ? Math.round(total * 1000 / starts) / 10 : null) : total;
  });
}
