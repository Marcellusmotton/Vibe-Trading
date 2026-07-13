import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Bitcoin as BitcoinIcon, RefreshCw } from "lucide-react";
import { api, type CryptoQuote } from "@/lib/api";
import { CandlestickChart } from "@/components/charts/CandlestickChart";
import { cn } from "@/lib/utils";

const SYMBOLS = ["BTC-USDT", "ETH-USDT", "SOL-USDT"] as const;
const RANGES: { label: string; days: number }[] = [
  { label: "30d", days: 30 },
  { label: "90d", days: 90 },
  { label: "180d", days: 180 },
  { label: "1y", days: 365 },
];

export function Bitcoin() {
  const { t } = useTranslation();
  const [symbol, setSymbol] = useState<string>("BTC-USDT");
  const [days, setDays] = useState<number>(90);
  const [quote, setQuote] = useState<CryptoQuote | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await api.getCryptoQuote(symbol, "1D", days);
      setQuote(result);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("bitcoin.failedToLoad"));
    } finally {
      setLoading(false);
    }
  }, [symbol, days, t]);

  useEffect(() => {
    load();
  }, [load]);

  const isUp = (quote?.change ?? 0) >= 0;

  return (
    <div className="flex flex-col gap-6 p-6 max-w-5xl mx-auto">
      <div className="flex items-center gap-3">
        <BitcoinIcon className="h-6 w-6 text-primary" />
        <h1 className="text-2xl font-bold">{t("bitcoin.title")}</h1>
      </div>

      <div className="flex flex-col gap-4 border rounded-lg p-4">
        <div className="flex flex-wrap gap-4">
          <div className="flex flex-col gap-1.5">
            <label className="text-sm font-medium">{t("bitcoin.symbol")}</label>
            <div className="flex gap-1.5">
              {SYMBOLS.map((s) => (
                <button
                  key={s}
                  onClick={() => setSymbol(s)}
                  className={cn(
                    "px-3 py-1.5 rounded text-sm border transition-colors",
                    symbol === s
                      ? "bg-primary text-primary-foreground"
                      : "border-muted-foreground/30 hover:border-primary"
                  )}
                >
                  {s}
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            <label className="text-sm font-medium">{t("bitcoin.range")}</label>
            <div className="flex gap-1.5">
              {RANGES.map((r) => (
                <button
                  key={r.days}
                  onClick={() => setDays(r.days)}
                  className={cn(
                    "px-3 py-1.5 rounded text-sm border transition-colors",
                    days === r.days
                      ? "bg-primary text-primary-foreground"
                      : "border-muted-foreground/30 hover:border-primary"
                  )}
                >
                  {r.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <button
          onClick={load}
          disabled={loading}
          className="self-start flex items-center gap-1.5 px-4 py-2 rounded-md bg-primary text-primary-foreground text-sm font-medium hover:opacity-90 disabled:opacity-50 transition-opacity"
        >
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          {loading ? t("bitcoin.loading") : t("bitcoin.refresh")}
        </button>
      </div>

      {error && (
        <div className="text-sm text-danger border border-danger/30 rounded p-3 bg-danger/5">
          {error}
        </div>
      )}

      {quote && (
        <div className="flex flex-wrap items-baseline gap-4 border rounded-lg p-4">
          <div>
            <p className="text-xs text-muted-foreground uppercase tracking-wide">{quote.symbol}</p>
            <p className="text-3xl font-bold">{quote.latest_price.toLocaleString(undefined, { maximumFractionDigits: 2 })}</p>
          </div>
          <p className={cn("text-lg font-medium", isUp ? "text-success" : "text-danger")}>
            {isUp ? "+" : ""}
            {quote.change.toLocaleString(undefined, { maximumFractionDigits: 2 })} ({isUp ? "+" : ""}
            {quote.change_pct.toFixed(2)}%)
          </p>
          <p className="text-xs text-muted-foreground ml-auto">
            {t("bitcoin.source")}: {quote.source}
          </p>
        </div>
      )}

      {quote && quote.bars.length > 0 && <CandlestickChart data={quote.bars} height={480} />}
    </div>
  );
}
