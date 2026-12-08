const redirectKey = "depositar.verification.redirectedAt";
const queryKey = "depositar.verification.query";
const cooldownMs = 10 * 60 * 1000;

function redirectedRecently() {
  const timestamp = Number(sessionStorage.getItem(redirectKey));
  return timestamp > 0 && Date.now() - timestamp < cooldownMs;
}

export function canAutomaticallyVerify() {
  try {
    return !redirectedRecently();
  } catch {
    return false;
  }
}

export function startVerification(automatic: boolean, query?: string) {
  try {
    if (automatic && redirectedRecently()) return false;
    sessionStorage.removeItem(queryKey);
    sessionStorage.setItem(redirectKey, String(Date.now()));
    if (query) sessionStorage.setItem(queryKey, query);
  } catch {
    // Without a tab-scoped cooldown an automatic redirect could loop.
    if (automatic) return false;
  }
  window.location.replace("/verify");
  return true;
}

export function takeVerificationQuery() {
  try {
    const query = sessionStorage.getItem(queryKey);
    sessionStorage.removeItem(queryKey);
    if (!redirectedRecently()) {
      sessionStorage.removeItem(redirectKey);
      return null;
    }
    return location.pathname === "/" ? query : null;
  } catch {
    return null;
  }
}
