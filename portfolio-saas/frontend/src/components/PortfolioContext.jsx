// Lattice top-bar portfolio selector state.
//
// `activeId` is the currently selected portfolio: null = "All portfolios"
// (the aggregate view across every account the user owns), or an account id.
// It persists to localStorage so a refresh keeps the selected portfolio, and
// every page reads it through `usePortfolio()` to scope its API calls via
// `?account=`.
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { isDemo, listAccounts } from "../api.js";

const PortfolioContext = createContext(null);
const ACTIVE_KEY = "lattice_active_account";

export function PortfolioProvider({ children, enabled }) {
  const [accounts, setAccounts] = useState([]);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(enabled);
  const [error, setError] = useState("");
  const [activeId, setActiveId] = useState(() => {
    // The example is somebody else's list of portfolios: it neither reads nor
    // overwrites which one this browser's member was looking at.
    const stored = isDemo() ? null : localStorage.getItem(ACTIVE_KEY);
    const id = stored ? Number(stored) : null;
    return Number.isFinite(id) ? id : null;
  });

  const reload = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const list = await listAccounts();
      setAccounts(list);
      setRevision((cur) => cur + 1);
      // If the active portfolio was deleted (or is stale), fall back to All.
      setActiveId((cur) =>
        cur != null && list.some((a) => a.id === cur) ? cur : null
      );
      return list;
    } catch (requestError) {
      setError(requestError.message || "Could not load portfolios.");
      return [];
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (enabled) reload();
    else {
      setAccounts([]);
      setActiveId(null);
      setError("");
      setLoading(false);
    }
  }, [enabled, reload]);

  const setActive = useCallback((id) => {
    setActiveId(id);
    if (isDemo()) return;
    if (id == null) localStorage.removeItem(ACTIVE_KEY);
    else localStorage.setItem(ACTIVE_KEY, String(id));
  }, []);

  const [basis, setBasisState] = useState(() => {
    const saved = localStorage.getItem("lattice_basis");
    if (saved === "usd_real") return "usd_denominated";
    if (saved === "nominal") return "nominal_toman";
    // Real Toman and USDT left the picker; a saved choice of either falls back
    // rather than silently pricing every screen in a basis nobody can see.
    if (saved === "real_toman" || saved === "usdt_denominated") return "nominal_toman";
    return saved || "nominal_toman";
  });

  const setBasis = useCallback((newBasis) => {
    setBasisState(newBasis);
    localStorage.setItem("lattice_basis", newBasis);
  }, []);

  return (
    <PortfolioContext.Provider
      value={{ accounts, activeId, setActive, reload, loading, error, basis, setBasis, revision }}
    >
      {children}
    </PortfolioContext.Provider>
  );
}

export function usePortfolio() {
  const ctx = useContext(PortfolioContext);
  if (!ctx) throw new Error("usePortfolio must be used within PortfolioProvider");
  return ctx;
}
