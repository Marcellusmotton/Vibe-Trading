import { useState } from "react";
import { useTranslation } from "react-i18next";
import { TrendingUp } from "lucide-react";
import { cn } from "@/lib/utils";

const EXPIRATION_CHOICES = [2, 4, 6, 8] as const;
const DEFAULT_LIMIT = 25;

interface OptionContract {
  contract_symbol: string | null;
  type: "call" | "put";
  strike: number | null;
  last_price: number | null;
  bid: number | null;
  ask: number | null;
  volume: number;
  open_interest: number;
  implied_volatility: number | null;
  in_the_money: boolean | null;
  expiration: number | null;
}

interface HighVolumeResponse {
  ticker: string;
  underlying_price: number | null;
  expirations_scanned: (number | null)[];
  contract_count: number;
  contracts: OptionContract[];
}

export function OptionsDashboard() {
  const { t } = useTranslation();
  const [ticker, setTicker] = useState("BBAI");
  const [expirations, setExpirations] = useState<number>(4);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<HighVolumeResponse | null>(null);

  const scan = async () => {
    const symbol = ticker.trim().toUpperCase();
    if (!symbol) return;
    setError(null);
    setLoading(true);
    try {
      const result = await request<HighVolumeResponse>(
        `/options/${encodeURIComponent(symbol)}/high-volume?limit=${DEFAULT_LIMIT}&expirations=${expirations}`
      );
      setData(result);
    } catch (e) {
      setData(null);
      setError(e instanceof Error ? e.message : t("optionsDashboard.failedToLoad"));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex flex-col gap-6 p-6 max-w-5xl mx-auto">
      <div className="flex items-center gap-3">
        <TrendingUp className="h-6 w-6 text-primary" />
        <div>
          <h1 className="text-2xl font-bold">{t("optionsDashboard.title")}</h1>
          <p className="text-sm text-muted-foreground">{t("optionsDashboard.subtitle")}</p>
        </div>
      </div>

      <div className="flex flex-col gap-4 border rounded-lg p-4">
        <div className="flex flex-wrap gap-4">
          <div className="flex flex-col gap-1.5">
            <label className="text-sm font-medium">{t("optionsDashboard.ticker")}</label>
            <input
              type="text"
              value={ticker}
              onChange={(e) => setTicker(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void scan()}
              placeholder="BBAI"
              className="w-32 px-3 py-2 rounded-md border bg-background text-sm uppercase"
            />
          </div>

          <div className="flex flex-col gap-1.5">
            <label className="text-sm font-medium">{t("optionsDashboard.expirationsToScan")}</label>
            <div className="flex gap-1.5">
              {EXPIRATION_CHOICES.map((n) => (
                <button
                  key={n}
                  onClick={() => setExpirations(n)}
                  className={cn(
                    "px-3 py-1.5 rounded text-sm border transition-colors",
                    expirations === n
                      ? "bg-primary text-primary-foreground"
                      : "border-muted-foreground/30 hover:border-primary"
                  )}
                >
                  {n}
                </button>
              ))}
            </div>
          </div>
        </div>

        <button
          onClick={() => void scan()}
          disabled={loading}
          className="self-start px-4 py-2 rounded-md bg-primary text-primary-foreground text-sm font-medium hover:opacity-90 disabled:opacity-50 transition-opacity"
        >
          {loading ? t("optionsDashboard.scanning") : t("optionsDashboard.scan")}
        </button>
      </div>

      {error ? (
        <div className="text-sm text-danger border border-danger/30 rounded p-3 bg-danger/5">
          {error}
        </div>
      ) : null}

      {data ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-4 text-sm text-muted-foreground">
            {Number.isFinite(data.underlying_price) ? (
              <span>
                {data.ticker} {t("optionsDashboard.underlyingPrice")}:{" "}
                <span className="font-mono font-medium text-foreground">
                  {formatPrice(data.underlying_price)}
                </span>
              </span>
            ) : null}
            <span>{t("optionsDashboard.contractsScanned", { count: data.contract_count })}</span>
          </div>

          {data.contracts.length === 0 ? (
            <div className="rounded-md border border-dashed p-8 text-center text-sm text-muted-foreground">
              {t("optionsDashboard.empty")}
            </div>
          ) : (
            <div className="overflow-x-auto rounded-lg border">
              <table className="w-full text-sm">
                <thead className="bg-muted/40 text-xs uppercase text-muted-foreground">
                  <tr>
                    <th className="px-3 py-2 text-left">#</th>
                    <th className="px-3 py-2 text-left">{t("optionsDashboard.columnContract")}</th>
                    <th className="px-3 py-2 text-left">{t("optionsDashboard.columnType")}</th>
                    <th className="px-3 py-2 text-right">{t("optionsDashboard.columnStrike")}</th>
                    <th className="px-3 py-2 text-left">{t("optionsDashboard.columnExpiration")}</th>
                    <th className="px-3 py-2 text-right">{t("optionsDashboard.columnLast")}</th>
                    <th className="px-3 py-2 text-right">{t("optionsDashboard.columnBidAsk")}</th>
                    <th className="px-3 py-2 text-right">{t("optionsDashboard.columnVolume")}</th>
                    <th className="px-3 py-2 text-right">{t("optionsDashboard.columnOpenInterest")}</th>
                    <th className="px-3 py-2 text-right">{t("optionsDashboard.columnIv")}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.contracts.map((contract, index) => (
                    <tr
                      key={contract.contract_symbol || index}
                      className={cn(
                        "border-t transition-colors hover:bg-muted/30",
                        contract.in_the_money ? "bg-primary/5" : undefined
                      )}
                    >
                      <td className="px-3 py-2 text-muted-foreground">{index + 1}</td>
                      <td className="px-3 py-2 font-mono text-xs">
                        {contract.contract_symbol || "-"}
                      </td>
                      <td className="px-3 py-2">
                        <span
                          className={cn(
                            "rounded px-1.5 py-0.5 text-xs font-medium",
                            contract.type === "call"
                              ? "bg-success/10 text-success"
                              : "bg-danger/10 text-danger"
                          )}
                        >
                          {contract.type === "call" ? t("optionsDashboard.call") : t("optionsDashboard.put")}
                        </span>
                        {contract.in_the_money ? (
                          <span className="ml-1 text-[10px] text-muted-foreground">
                            {t("optionsDashboard.itm")}
                          </span>
                        ) : null}
                      </td>
                      <td className="px-3 py-2 text-right font-mono">{formatPrice(contract.strike)}</td>
                      <td className="px-3 py-2">{formatExpiration(contract.expiration)}</td>
                      <td className="px-3 py-2 text-right font-mono">{formatPrice(contract.last_price)}</td>
                      <td className="px-3 py-2 text-right font-mono text-xs text-muted-foreground">
                        {formatPrice(contract.bid)} / {formatPrice(contract.ask)}
                      </td>
                      <td className="px-3 py-2 text-right font-mono font-semibold">
                        {formatInt(contract.volume)}
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-muted-foreground">
                        {formatInt(contract.open_interest)}
                      </td>
                      <td className="px-3 py-2 text-right font-mono text-muted-foreground">
                        {formatPercent(contract.implied_volatility)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}

function formatPrice(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `$${value.toFixed(2)}` : "-";
}

function formatInt(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? value.toLocaleString() : "-";
}

function formatPercent(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${(value * 100).toFixed(0)}%` : "-";
}

function formatExpiration(epochSeconds: number | null | undefined): string {
  if (typeof epochSeconds !== "number" || !Number.isFinite(epochSeconds)) return "-";
  return new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  }).format(new Date(epochSeconds * 1000));
}

// Minimal request helper mirroring Correlation.tsx (public, unauthenticated endpoint).
async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...options?.headers },
    ...options,
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      detail = body.detail || body.message || detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  const text = await res.text();
  return text ? JSON.parse(text) : ({} as T);
}
