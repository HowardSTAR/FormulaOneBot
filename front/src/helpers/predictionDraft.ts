// The guest draft is a one-way handoff through /account?returnTo=predictions.
// Never open an unclaimed draft in a signed-in account (or another Mini App).
const pending = 'prediction-draft:guest';

export function stageDraft(season: number, round: number, form: object) {
  sessionStorage.setItem(pending, JSON.stringify({season, round, form}));
}

export function draftKey(id: number, season: number, round: number) {
  return `prediction-draft:user:${id}:${season}:${round}`;
}

export function claimDraft(id: number) {
  try {
    const data = sessionStorage.getItem(pending);
    if (!data) return;
    sessionStorage.removeItem(pending);
    const {season, round, form} = JSON.parse(data);
    if (Number.isInteger(season) && Number.isInteger(round) && form && typeof form === 'object')
      sessionStorage.setItem(draftKey(id, season, round), JSON.stringify(form));
  } catch { /* Optional storage must not block login. */ }
}

export function clearDrafts() {
  try {
    for (let i = sessionStorage.length - 1; i >= 0; i--) {
      const key = sessionStorage.key(i);
      if (key?.startsWith('prediction-draft:')) sessionStorage.removeItem(key);
    }
  } catch { /* Storage may be disabled. */ }
}
