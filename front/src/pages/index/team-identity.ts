const redBullNames = new Set(['red bull', 'red bull racing', 'oracle red bull racing', 'red bull racing honda rbpt', 'red_bull']);

export function favoriteTeamName(name: string) {
  return redBullNames.has(name.trim().toLowerCase()) ? 'Red Bull' : name;
}

export function homeTeamIdentity(id: string, name: string) {
  const value = `${id} ${name}`.toLowerCase().replace(/[^a-z]/g, '');
  return ['mclaren', 'mercedes', 'ferrari', 'redbull', 'williams', 'astonmartin', 'alpine', 'audi', 'cadillac', 'haas', 'racingbulls'].find(team => value.includes(team)) || 'unknown';
}
