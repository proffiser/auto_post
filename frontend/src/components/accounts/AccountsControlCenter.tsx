import { useEffect, useMemo, useState } from "react";
import { useAutoRefresh } from "@/lib/hooks";
import { accountPhonePath, openAccountPhone } from "@/lib/accountPhone";
import {
  BookmarkPlus,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Columns3,
  CircleHelp,
  Instagram,
  LayoutGrid,
  MonitorSmartphone,
  Music2,
  Plus,
  Search,
  SlidersHorizontal,
  Smartphone,
  X,
} from "lucide-react";
import { DeviceOverview } from "@/components/accounts/DeviceOverview";
import { DeviceMonitor } from "@/components/accounts/DeviceMonitor";
import { Avatar } from "@/components/ui/Avatar";
import { AccountStatusBadge, Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { RowMenu } from "@/components/ui/Menu";
import {
  Pagination,
  Table,
  TableShell,
  Td,
  Th,
  Tr,
} from "@/components/ui/Table";
import {
  accountWorkspaceApi,
  accountsApi,
  type AccountExperiment,
  type AccountSavedView,
  type VmosDevice,
} from "@/lib/api";
import { formatDateTime } from "@/lib/utils";
import { useToast } from "@/store/toast";
import type { Account, AccountClassification, AccountStatus } from "@/types";

type Tab =
  "all" | "by_device" | "by_campaign" | "by_geo" | "by_status" | "groups" | "experiments" | "proxies" | "campaigns";
type FilterKey =
  | "platform"
  | "geoCountry"
  | "deviceType"
  | "deviceProvider"
  | "deviceModel"
  | "deviceIds"
  | "theme"
  | "campaign"
  | "status"
  | "publishVia"
  | "networkType"
  | "proxy"
  | "language"
  | "monetization"
  | "accountSource"
  | "experiment"
  | "operator"
  | "tags";
type Filters = Partial<Record<FilterKey, string>>;
type Column =
  | "status"
  | "geo"
  | "theme"
  | "campaign"
  | "device"
  | "publisher"
  | "proxy"
  | "lastPost"
  | "views"
  | "likes"
  | "comments"
  | "shares"
  | "tags";
type BulkKind =
  | "campaign"
  | "geo"
  | "theme"
  | "device"
  | "proxy"
  | "status"
  | "tags"
  | "experiment"
  | "operator";

const TABS: { key: Tab; label: string }[] = [
  { key: "all", label: "Все аккаунты" },
  { key: "by_device", label: "По устройствам" },
  { key: "by_campaign", label: "По кампаниям" },
  { key: "by_geo", label: "По гео" },
  { key: "by_status", label: "По статусу" },
  { key: "groups", label: "Группы" },
  { key: "experiments", label: "Эксперименты" },
  { key: "proxies", label: "Прокси" },
  { key: "campaigns", label: "Кампании" },
];
const PRIMARY: FilterKey[] = [
  "platform",
  "geoCountry",
  "deviceType",
  "theme",
  "campaign",
  "status",
];
const MORE: FilterKey[] = [
  "deviceProvider",
  "deviceModel",
  "publishVia",
  "networkType",
  "proxy",
  "language",
  "monetization",
  "accountSource",
  "experiment",
  "operator",
  "tags",
];
const FILTER_LABEL: Record<FilterKey, string> = {
  platform: "Площадка",
  geoCountry: "Гео",
  deviceType: "Тип устройства",
  deviceProvider: "Провайдер",
  deviceModel: "Модель",
  deviceIds: "Телефоны",
  theme: "Тематика",
  campaign: "Кампания",
  status: "Статус",
  publishVia: "Публикатор",
  networkType: "Сеть",
  proxy: "Прокси",
  language: "Язык",
  monetization: "Монетизация",
  accountSource: "Источник",
  experiment: "Эксперимент",
  operator: "Оператор",
  tags: "Теги",
};
const COLUMN_LABEL: Record<Column, string> = {
  status: "Статус",
  geo: "Гео",
  theme: "Тематика",
  campaign: "Кампания",
  device: "Устройство",
  publisher: "Публикатор",
  proxy: "Сеть / прокси",
  lastPost: "Последний пост",
  views: "Просмотры",
  likes: "Лайки",
  comments: "Комментарии",
  shares: "Репосты",
  tags: "Теги",
};
const COLUMN_DESCRIPTION: Record<Column, string> = {
  status: "Текущее состояние аккаунта и доступность входа для публикации.",
  geo: "Страна и город или регион, указанные для аккаунта. Это классификация, а не текущая геолокация телефона.",
  theme: "Тематика контента, к которой вы отнесли аккаунт.",
  campaign: "Кампания, для которой используется аккаунт. Нажмите на название, чтобы отфильтровать список.",
  device: "Привязанное устройство и его ID. Нажмите, чтобы увидеть другие аккаунты на нём.",
  publisher: "Способ, которым система публикует ролики с этого аккаунта.",
  proxy: "Тип сети и адрес прокси. Пометка «Общий» означает, что адрес используют несколько аккаунтов.",
  lastPost: "Время последней публикации, известной системе.",
  views: "Сумма сохранённых просмотров опубликованных роликов. Это не прирост за 24 часа.",
  likes: "Сумма сохранённых лайков опубликованных роликов.",
  comments: "Сумма сохранённых комментариев опубликованных роликов.",
  shares: "Сумма сохранённых репостов опубликованных роликов.",
  tags: "Дополнительные свободные метки аккаунта. Показаны первые две.",
};
function HeaderHint({ description }: { description: string }) {
  return (
    <span
      className="inline-flex cursor-help align-middle text-fg-muted hover:text-accent"
      title={description}
    >
      <CircleHelp className="size-3.5" aria-hidden="true" />
      <span className="sr-only">{description}</span>
    </span>
  );
}

const DEFAULT_COLUMNS: Column[] = [
  "status",
  "geo",
  "campaign",
  "device",
  "proxy",
  "lastPost",
  "views",
  "likes",
  "comments",
  "tags",
];
const inputClass =
  "w-full rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm text-fg outline-none focus:border-accent";
const smallButton =
  "rounded-lg border border-border bg-surface-2 px-3 py-2 text-xs text-fg-dim transition-colors hover:border-accent/50 hover:text-fg";

function proxyHost(proxy?: string | null): string {
  if (!proxy) return "";
  try {
    return new URL(
      proxy.includes("://") ? proxy : `http://${proxy}`,
    ).hostname.toLowerCase();
  } catch {
    return "";
  }
}

function deviceId(account: Account): string {
  return account.vmosPadCode || account.classification?.deviceId || "";
}

function valueOf(
  account: Account,
  key: FilterKey,
  experiments: AccountExperiment[],
  devices: VmosDevice[],
): string {
  const c = account.classification ?? {};
  if (key === "platform") return account.platform;
  if (key === "status") return account.status;
  if (key === "publishVia") return account.publishVia;
  if (key === "proxy") return proxyHost(account.proxy);
  if (key === "deviceIds") return deviceId(account);
  if (key === "deviceProvider") return account.vmosPadCode ? "VMOS" : c.deviceProvider || "";
  if (key === "deviceModel") return devices.find((item) => item.padCode === deviceId(account))?.model || c.deviceModel || "";
  if (key === "deviceType")
    return (
      account.vmosPadCode ? "Cloud" : c.deviceType ||
      (account.publishVia === "browser" ? "Browser" : "")
    );
  if (key === "experiment")
    return experiments
      .filter((item) => item.members.some((m) => m.accountId === account.id))
      .map((item) => item.name)
      .join(" · ");
  if (key === "tags") return (c.tags ?? []).join(" · ");
  return String(c[key as keyof AccountClassification] ?? "");
}

function matches(
  account: Account,
  filters: Filters,
  experiments: AccountExperiment[],
  devices: VmosDevice[],
): boolean {
  return Object.entries(filters).every(([key, wanted]) => {
    if (!wanted) return true;
    if (key === "deviceIds") return wanted.split(",").includes(deviceId(account));
    if (key === "deviceType" && wanted === "VMOS" && account.vmosPadCode) return true;
    if (key === "tags")
      return (
        account.classification?.tags?.some(
          (tag) => tag.toLocaleLowerCase() === wanted.toLocaleLowerCase(),
        ) ?? false
      );
    if (key === "experiment")
      return experiments.some(
        (item) =>
          item.name === wanted &&
          item.members.some((member) => member.accountId === account.id),
      );
    return (
      valueOf(account, key as FilterKey, experiments, devices).toLocaleLowerCase() ===
      wanted.toLocaleLowerCase()
    );
  });
}

function grouping(
  accounts: Account[],
  getKey: (account: Account) => string,
): [string, Account[]][] {
  const map = new Map<string, Account[]>();
  accounts.forEach((account) => {
    const key = getKey(account) || "Не указано";
    map.set(key, [...(map.get(key) ?? []), account]);
  });
  return [...map.entries()].sort((a, b) => b[1].length - a[1].length);
}

export function AccountsControlCenter({
  accounts,
  loading,
  onRefresh,
  onAdd,
  onCopies,
  onEdit,
  onCheck,
  onManualLogin,
  onMailbox,
  onPhone,
  onCookies,
  onPause,
  onEndWarmup,
  onDelete,
  profileTaskId,
}: {
  accounts: Account[];
  loading: boolean;
  onRefresh: () => void;
  onAdd: () => void;
  onCopies?: () => void;
  onEdit: (account: Account) => void;
  onCheck: (account: Account) => void;
  onManualLogin: (account: Account) => void;
  onMailbox: (account: Account) => void;
  onPhone: (account: Account) => void;
  onCookies: (account: Account) => void;
  onPause: (account: Account) => void;
  onEndWarmup: (account: Account) => void;
  onDelete: (account: Account) => void;
  profileTaskId?: string | null;
}) {
  const toast = useToast();
  const [tab, setTab] = useState<Tab>("all");
  const [collapsedGroups, setCollapsedGroups] = useState<string[]>([]);
  const [monitorOpen, setMonitorOpen] = useState(false);
  const [viewsOpen, setViewsOpen] = useState(true);
  const [moreFilters, setMoreFilters] = useState(false);
  const [filters, setFilters] = useState<Filters>({});
  const [search, setSearch] = useState("");
  const [builtin, setBuiltin] = useState("all");
  const [selectedView, setSelectedView] = useState<string | null>(null);
  const [views, setViews] = useState<AccountSavedView[]>([]);
  const [experiments, setExperiments] = useState<AccountExperiment[]>([]);
  const [devices, setDevices] = useState<VmosDevice[]>([]);
  const [deviceError, setDeviceError] = useState("");
  const [activity, setActivity] = useState<
    Record<
      string,
      {
        lastPostAt: string | null;
        lastPostViews: number | null;
        postCount: number;
        measuredPostCount: number;
        views: number | null;
        likes: number | null;
        comments: number | null;
        shares: number | null;
        metricsUpdatedAt: string | null;
      }
    >
  >({});
  const [selected, setSelected] = useState<string[]>([]);
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(25);
  const [columns, setColumns] = useState<Column[]>(() => {
    try {
      const stored = JSON.parse(
        localStorage.getItem("nerra.accounts.columns") || "null",
      );
      if (!Array.isArray(stored)) return DEFAULT_COLUMNS;
      const migrated = stored.map((key) => key === "views24h" ? "views" : key)
        .filter((key): key is Column => key in COLUMN_LABEL);
      return [...new Set([...migrated, "views", "likes", "comments"])] as Column[];
    } catch {
      return DEFAULT_COLUMNS;
    }
  });
  const [drawer, setDrawer] = useState<{
    kind: "account" | "device" | "proxy";
    id: string;
  } | null>(null);
  const [classification, setClassification] = useState<AccountClassification>(
    {},
  );
  const [tagsText, setTagsText] = useState("");
  const [editingClassification, setEditingClassification] = useState(false);
  const [saving, setSaving] = useState(false);
  const [bulk, setBulk] = useState<BulkKind | null>(null);
  const [bulkValue, setBulkValue] = useState("");
  const [bulkArm, setBulkArm] = useState("A");
  const [viewDialog, setViewDialog] = useState<{
    id?: string;
    name: string;
    filters: Filters;
  } | null>(null);
  const [experimentName, setExperimentName] = useState<string | null>(null);
  const [proxyHistory, setProxyHistory] = useState<
    { username: string; lastUsedAt: string }[]
  >([]);

  const reloadWorkspace = () => {
    void accountWorkspaceApi
      .views()
      .then(setViews)
      .catch(() => toast.error("Не загрузились представления"));
    void accountWorkspaceApi
      .experiments()
      .then(setExperiments)
      .catch(() => toast.error("Не загрузились эксперименты"));
  };
  useEffect(() => {
    reloadWorkspace();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    void accountsApi
      .vmosDevices()
      .then((items) => { setDevices(items); setDeviceError(""); })
      .catch(() => { setDevices([]); setDeviceError("Не удалось получить состояние телефонов VMOS. Привязки аккаунтов доступны, состояние устройств неизвестно."); });
  }, [accounts]);
  const reloadActivity = () => {
    void accountWorkspaceApi
      .activity()
      .then(setActivity)
      .catch(() => undefined);
  };
  useEffect(reloadActivity, [accounts]);
  useAutoRefresh(reloadActivity);
  useEffect(() => {
    if (drawer?.kind === "proxy")
      void accountWorkspaceApi
        .proxyHistory(drawer.id)
        .then(setProxyHistory)
        .catch(() => setProxyHistory([]));
  }, [drawer]);
  useEffect(() => {
    localStorage.setItem("nerra.accounts.columns", JSON.stringify(columns));
  }, [columns]);
  const currentAccount =
    drawer?.kind === "account"
      ? accounts.find((item) => item.id === drawer.id)
      : undefined;
  useEffect(() => {
    setClassification(currentAccount?.classification ?? {});
    setTagsText((currentAccount?.classification?.tags ?? []).join(", "));
    setEditingClassification(false);
  }, [currentAccount?.id]);

  const shared = useMemo(
    () =>
      grouping(
        accounts.filter((a) => proxyHost(a.proxy)),
        (a) => proxyHost(a.proxy),
      ),
    [accounts],
  );
  const sharedCounts = Object.fromEntries(
    shared.map(([host, list]) => [host, list.length]),
  );
  const countAttention = (a: Account) =>
    ["error", "restricted", "shadow_banned", "banned"].includes(a.status) ||
    (a.publishVia === "vmos"
      ? !a.hasVmosLogin && !a.hasVmosManualLogin
      : !a.hasSession);
  const readyForActions = (a: Account) =>
    a.publishVia !== "vmos" || (a.platform === "tiktok"
      ? a.vmosLoginState === "success"
      : a.hasVmosManualLogin);
  const builtins = [
    { key: "all", label: "Все аккаунты", count: accounts.length },
    {
      key: "favorites",
      label: "Избранное",
      count: accounts.filter((a) => a.classification?.favorite).length,
    },
    {
      key: "attention",
      label: "Требуют внимания",
      count: accounts.filter(countAttention).length,
    },
    {
      key: "active",
      label: "Активные",
      count: accounts.filter((a) => a.status === "active" && readyForActions(a)).length,
    },
    {
      key: "warming_up",
      label: "Прогрев",
      count: accounts.filter((a) => a.status === "warming_up").length,
    },
    {
      key: "restricted",
      label: "Ограниченные",
      count: accounts.filter(
        (a) => a.status === "restricted" || a.status === "shadow_banned",
      ).length,
    },
    {
      key: "banned",
      label: "Заблокированные",
      count: accounts.filter((a) => a.status === "banned").length,
    },
    {
      key: "low_views",
      label: "Мало просмотров",
      count: accounts.filter(
        (a) =>
          activity[a.id]?.lastPostViews != null &&
          activity[a.id].lastPostViews! < 100,
      ).length,
    },
    {
      key: "new",
      label: "Новые аккаунты",
      count: accounts.filter(
        (a) =>
          a.createdAt &&
          Date.now() - new Date(a.createdAt).getTime() < 7 * 86400000,
      ).length,
    },
  ];
  const filtered = accounts.filter((account) => {
    if (
      search &&
      ![
        account.username,
        account.id,
        account.displayName,
        account.groupTag,
        account.classification?.campaign,
        account.classification?.theme,
        ...(account.classification?.tags ?? []),
        deviceId(account),
        devices.find((item) => item.padCode === deviceId(account))?.name,
        devices.find((item) => item.padCode === deviceId(account))?.model,
        account.classification?.deviceName,
        account.classification?.deviceModel,
        account.classification?.externalIp,
        proxyHost(account.proxy),
      ].some((text) =>
        text?.toLocaleLowerCase().includes(search.toLocaleLowerCase()),
      )
    )
      return false;
    if (!matches(account, filters, experiments, devices)) return false;
    if (builtin === "favorites" && !account.classification?.favorite)
      return false;
    if (builtin === "attention" && !countAttention(account)) return false;
    if (
      builtin === "restricted" &&
      !["restricted", "shadow_banned"].includes(account.status)
    )
      return false;
    if (
      builtin === "low_views" &&
      (activity[account.id]?.lastPostViews == null ||
        activity[account.id].lastPostViews! >= 100)
    )
      return false;
    if (
      builtin === "new" &&
      (!account.createdAt ||
        Date.now() - new Date(account.createdAt).getTime() >= 7 * 86400000)
    )
      return false;
    if (
      ["active", "warming_up", "banned"].includes(builtin) &&
      account.status !== builtin
    )
      return false;
    if (builtin === "active" && !readyForActions(account)) return false;
    return true;
  });
  const knownDeviceIds = [...new Set([
    ...devices.map((item) => item.padCode),
    ...accounts.map(deviceId).filter(Boolean),
  ])];
  const scopedIds = (filters.deviceIds || "").split(",").filter(Boolean);
  const scopedAccounts = scopedIds.length
    ? accounts.filter((account) => scopedIds.includes(deviceId(account))).length
    : accounts.length;
  const toggleScope = (id: string) => {
    const next = scopedIds.includes(id) ? scopedIds.filter((item) => item !== id) : [...scopedIds, id];
    setSelectedView(null);
    setFilters((old) => ({ ...old, deviceIds: next.join(",") || undefined }));
    setPage(1);
    setSelected([]);
  };
  const pageItems = filtered.slice((page - 1) * perPage, page * perPage);
  const chooseFilters = (next: Filters) => {
    setFilters(next);
    setPage(1);
    setSelected([]);
    setTab("all");
  };
  const setFilter = (key: FilterKey, value: string) => {
    setSelectedView(null);
    chooseFilters({ ...filters, [key]: value || undefined });
  };

  function optionsFor(key: FilterKey): string[] {
    const values =
      key === "tags"
        ? accounts.flatMap((account) => account.classification?.tags ?? [])
        : key === "experiment"
          ? experiments.map((item) => item.name)
          : accounts.map((account) => valueOf(account, key, experiments, devices));
    const options = [...new Set(values.filter(Boolean))].sort();
    if (key === "status")
      options.push(
        ...(["restricted", "banned", "paused"] as const).filter(
          (item) => !options.includes(item),
        ),
      );
    return options;
  }

  function filterSelect(key: FilterKey) {
    const options = optionsFor(key);
    return (
      <label
        key={key}
        className="relative flex min-w-[112px] items-center gap-1 rounded-lg border border-border bg-surface-2 px-2.5 py-1.5 text-xs text-fg-dim"
      >
        <span className="whitespace-nowrap">{FILTER_LABEL[key]}:</span>
        <select
          aria-label={FILTER_LABEL[key]}
          value={filters[key] ?? ""}
          onChange={(e) => setFilter(key, e.target.value)}
          className="min-w-0 max-w-[110px] flex-1 bg-transparent text-xs text-fg outline-none"
        >
          <option value="">Все</option>
          {options.map((value) => (
            <option key={value} value={value}>
              {value}
            </option>
          ))}
        </select>
        <ChevronDown className="size-3 shrink-0" />
      </label>
    );
  }

  function renderGroupedAccounts(kind: "device" | "campaign" | "geo" | "status") {
    const groups = grouping(filtered, (account) =>
      kind === "device" ? deviceId(account) :
      kind === "campaign" ? account.classification?.campaign || "" :
      kind === "geo" ? account.classification?.geoCountry || "" : account.status);
    return <div className="space-y-3">
      {groups.map(([name, group]) => {
        const device = kind === "device" ? devices.find((item) => item.padCode === name) : undefined;
        const linked = group.find((account) => account.vmosPadCode === name);
        const ip = group.map((account) => account.classification?.externalIp || proxyHost(account.proxy)).find(Boolean);
        return <section key={name} className="overflow-hidden rounded-xl border border-border bg-surface/60">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border p-3">
            <button type="button" onClick={() => setCollapsedGroups((old) => old.includes(`${kind}:${name}`) ? old.filter((key) => key !== `${kind}:${name}`) : [...old, `${kind}:${name}`])} className="flex items-center gap-2 text-left">
              <ChevronDown className={`size-4 shrink-0 text-fg-muted transition-transform ${collapsedGroups.includes(`${kind}:${name}`) ? "-rotate-90" : ""}`} />
              <span>
              <span className="flex items-center gap-2 font-medium text-fg">
                {kind === "device" ? <Smartphone className="size-4 text-accent" /> : <LayoutGrid className="size-4 text-accent" />}
                {device?.name || (kind === "device" ? group[0]?.classification?.deviceName : null) || name}
                {device && <span className={`size-2 rounded-full ${device.status === "online" ? "bg-ok" : device.status === "busy" ? "bg-warn" : device.status === "error" ? "bg-danger" : "bg-fg-muted"}`} title={device.status} />}
              </span>
              <span className="mt-1 block text-xs text-fg-muted">{kind === "device" ? `${device?.model || group[0]?.classification?.deviceModel || "Модель не указана"} · ${group.length} аккаунтов · ${device?.countryName || group[0]?.classification?.geoCountry || "Гео не указано"}${ip ? ` · ${ip}` : ""}` : `${group.length} аккаунтов`}</span>
              </span>
            </button>
            {kind === "device" && name !== "Не указано" && <div className="flex gap-2">
              <button type="button" className={smallButton} onClick={() => setDrawer({ kind: "device", id: name })}>Предпросмотр</button>
              {linked && <button type="button" className={smallButton} onClick={() => window.open(`/devices/vmos/${encodeURIComponent(linked.id)}/live`, '_blank', 'popup,width=560,height=960,noopener,noreferrer')}>Открыть экран</button>}
            </div>}
          </div>
          {!collapsedGroups.includes(`${kind}:${name}`) && <div className="divide-y divide-border/50">
            {group.map((account) => <button key={account.id} type="button" onClick={() => setDrawer({ kind: "account", id: account.id })}
              className="flex w-full items-center gap-3 px-3 py-2 text-left hover:bg-surface-2">
              <Avatar name={account.username} src={account.avatarUrl} size="sm" />
              <span className="min-w-0 flex-1 truncate text-sm text-fg">{account.username}</span>
              <span className="hidden text-xs text-fg-muted sm:inline">{account.platform}</span>
              <AccountStatusBadge status={account.status} />
            </button>)}
          </div>}
        </section>;
      })}
      {!groups.length && <p className="card p-6 text-sm text-fg-muted">По выбранным фильтрам аккаунтов нет.</p>}
    </div>;
  }

  async function saveView() {
    if (!viewDialog?.name.trim()) return;
    try {
      if (viewDialog.id)
        await accountWorkspaceApi.updateView(
          viewDialog.id,
          viewDialog.name.trim(),
          viewDialog.filters as Record<string, string>,
        );
      else
        await accountWorkspaceApi.createView(
          viewDialog.name.trim(),
          viewDialog.filters as Record<string, string>,
        );
      setViewDialog(null);
      reloadWorkspace();
      toast.success("Представление сохранено");
    } catch (error) {
      toast.error(
        "Не удалось сохранить",
        error instanceof Error ? error.message : undefined,
      );
    }
  }

  async function runBulk() {
    if (!bulk || !bulkValue.trim()) return;
    if (bulk === "geo" && bulkValue.trim().length > 3) {
      toast.error("Укажите код страны из двух или трёх букв, например US");
      return;
    }
    if (
      bulk === "device" &&
      selected.some(
        (id) =>
          !["tiktok", "instagram"].includes(accounts.find((account) => account.id === id)?.platform ?? ""),
      )
    ) {
      toast.error("Телефон VMOS можно назначить только TikTok или Instagram аккаунтам");
      return;
    }
    setSaving(true);
    try {
      if (bulk === "experiment") {
        await accountWorkspaceApi.addExperimentMembers(
          bulkValue,
          selected,
          bulkArm,
        );
        reloadWorkspace();
      } else {
        for (const id of selected) {
          const account = accounts.find((item) => item.id === id)!;
          const patch =
            bulk === "status"
              ? { status: bulkValue as AccountStatus }
              : bulk === "proxy"
                ? { proxy: bulkValue }
                : bulk === "device"
                  ? { vmosPadCode: bulkValue, publishVia: "vmos" as const }
                  : {
                      classification:
                        bulk === "tags"
                          ? {
                              tags: [
                                ...new Set([
                                  ...(account.classification?.tags ?? []),
                                  ...bulkValue
                                    .split(",")
                                    .map((tag) => tag.trim())
                                    .filter(Boolean),
                                ]),
                              ],
                            }
                          : {
                              [(
                                {
                                  campaign: "campaign",
                                  geo: "geoCountry",
                                  theme: "theme",
                                  operator: "operator",
                                } as const
                              )[bulk]]: bulkValue,
                            },
                    };
          await accountsApi.update(id, patch);
        }
        onRefresh();
      }
      setBulk(null);
      setSelected([]);
      setBulkValue("");
      toast.success("Аккаунты обновлены");
    } catch (error) {
      toast.error(
        "Не все изменения сохранены",
        error instanceof Error ? error.message : undefined,
      );
      onRefresh();
    } finally {
      setSaving(false);
    }
  }

  async function saveClassification() {
    if (!currentAccount) return;
    setSaving(true);
    try {
      await accountsApi.update(currentAccount.id, {
        classification: {
          ...classification,
          tags: tagsText
            .split(",")
            .map((tag) => tag.trim())
            .filter(Boolean),
        },
      });
      onRefresh();
      setEditingClassification(false);
      toast.success("Классификация сохранена");
    } catch (error) {
      toast.error(
        "Не удалось сохранить",
        error instanceof Error ? error.message : undefined,
      );
    } finally {
      setSaving(false);
    }
  }

  const viewFilterControls = viewDialog && (
    <div className="mt-4 grid grid-cols-2 gap-2">
      {[...PRIMARY, ...MORE].map((key) => (
        <label key={key} className="text-[11px] text-fg-muted">
          {FILTER_LABEL[key]}
          <select
            className="mt-1 w-full rounded-lg border border-border bg-surface-2 px-2 py-2 text-xs text-fg"
            value={viewDialog.filters[key] ?? ""}
            onChange={(event) =>
              setViewDialog({
                ...viewDialog,
                filters: {
                  ...viewDialog.filters,
                  [key]: event.target.value || undefined,
                },
              })
            }
          >
            <option value="">Все</option>
            {optionsFor(key).map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </label>
      ))}
      <fieldset className="col-span-2 rounded-lg border border-border p-3">
        <legend className="px-1 text-[11px] text-fg-muted">Устройства в представлении</legend>
        <div className="flex max-h-36 flex-wrap gap-2 overflow-y-auto">
          {knownDeviceIds.map((id) => <label key={id} className="flex items-center gap-1 text-xs text-fg-dim">
            <input type="checkbox" checked={(viewDialog.filters.deviceIds || "").split(",").includes(id)}
              onChange={() => {
                const chosen = (viewDialog.filters.deviceIds || "").split(",").filter(Boolean);
                const next = chosen.includes(id) ? chosen.filter((value) => value !== id) : [...chosen, id];
                setViewDialog({ ...viewDialog, filters: { ...viewDialog.filters, deviceIds: next.join(",") || undefined } });
              }} />
            {devices.find((device) => device.padCode === id)?.name || id}
          </label>)}
          {!knownDeviceIds.length && <span className="text-xs text-fg-muted">Нет привязанных устройств</span>}
        </div>
      </fieldset>
    </div>
  );

  const renderCards = (
    items: [string, Account[]][],
    kind: "device" | "proxy" | "campaign" | "group",
  ) => (
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
      {items.map(([name, group]) => (
        <button
          key={name}
          type="button"
          onClick={() => {
            if (kind === "device" || kind === "proxy")
              setDrawer({ kind, id: name });
            else {
              setBuiltin("all");
              if (kind === "group") {
                const view = views.find((item) => item.name === name);
                if (view) {
                  setSelectedView(view.id);
                  chooseFilters(view.filters as Filters);
                }
              } else chooseFilters({ campaign: name });
            }
          }}
          className="card p-4 text-left transition-colors hover:border-accent/50"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex size-9 items-center justify-center rounded-lg bg-accent/10 text-accent">
              <LayoutGrid className="size-4" />
            </div>
            <span className="text-xs text-fg-muted">
              {group.length} аккаунтов
            </span>
          </div>
          <h3 className="mt-3 truncate text-sm font-semibold text-fg">
            {kind === "device"
              ? devices.find((item) => item.padCode === name)?.name || name
              : name}
          </h3>
          {kind === "device" &&
            name !== devices.find((item) => item.padCode === name)?.name && (
              <p className="mt-1 truncate text-[11px] text-fg-muted">
                ID: {name}
              </p>
            )}
          <p className="mt-1 text-xs text-fg-muted">
            {group.filter((a) => a.status === "active").length} активных ·{" "}
            {group.filter(countAttention).length} требуют внимания
          </p>
          {kind === "device" && (
            <p className="mt-2 truncate text-xs text-fg-muted">
              {group[0].classification?.deviceType ||
                (group[0].vmosPadCode ? "VMOS" : "Устройство")}{" "}
              ·{" "}
              {devices.find((item) => item.padCode === name)?.countryName ||
                group[0].classification?.geoCountry ||
                "Гео не указано"}
            </p>
          )}
          {kind === "proxy" && (
            <p
              className={`mt-2 text-xs ${group.length > 1 ? "text-warn" : "text-fg-muted"}`}
            >
              {group[0].classification?.networkType || "Тип сети не указан"} ·{" "}
              {group.length > 1
                ? `Общий прокси ×${group.length}`
                : "Один аккаунт"}
            </p>
          )}
          {kind === "campaign" && (
            <p className="mt-2 truncate text-xs text-fg-muted">
              {[
                ...new Set(
                  group.map((a) => a.classification?.theme).filter(Boolean),
                ),
              ].join(" · ") || "Тематика не указана"}
            </p>
          )}
          {kind === "group" && (
            <p className="mt-2 truncate text-xs text-fg-muted">
              Кампании:{" "}
              {[
                ...new Set(
                  group.map((a) => a.classification?.campaign).filter(Boolean),
                ),
              ].join(", ") || "—"}
            </p>
          )}
          <div className="mt-3 flex flex-wrap gap-1.5">
            {[...new Set(group.map((a) => a.platform))].map((platform) => (
              <Badge key={platform} dot={false}>
                {platform}
              </Badge>
            ))}
          </div>
        </button>
      ))}
      {!items.length && (
        <div className="card col-span-full px-6 py-12 text-center text-sm text-fg-muted">
          Пока нет данных для этого раздела.
        </div>
      )}
    </div>
  );

  return (
    <div className="min-w-0">
      <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-fg">
            Аккаунты
          </h1>
          <p className="mt-1 text-sm text-fg-muted">
            Управление аккаунтами, кампаниями и инфраструктурой
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-2 rounded-lg border border-border bg-surface px-3 py-2 text-fg-muted">
            <Search className="size-4" />
            <input
              aria-label="Поиск аккаунтов"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setPage(1);
                setSelected([]);
              }}
              placeholder="Поиск аккаунтов…"
              className="w-40 bg-transparent text-sm text-fg outline-none sm:w-56"
            />
          </label>
          {onCopies && <Button icon={<Smartphone className="size-4" />} onClick={onCopies}>Копии TikTok</Button>}
          <Button
            variant="primary"
            icon={<Plus className="size-4" />}
            onClick={onAdd}
          >
            Добавить аккаунт
          </Button>
        </div>
      </div>
      <nav
        className="mb-4 flex gap-1 overflow-x-auto border-b border-border"
        aria-label="Разделы аккаунтов"
      >
        {TABS.map((item) => (
          <button
            key={item.key}
            type="button"
            onClick={() => setTab(item.key)}
            className={`whitespace-nowrap border-b-2 px-3 py-2.5 text-sm ${tab === item.key ? "border-accent text-fg" : "border-transparent text-fg-muted hover:text-fg"}`}
          >
            {item.label}
          </button>
        ))}
      </nav>
      <div className="mb-4 grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
        {(
          [
            ["all", "Всего", accounts.length, "text-accent-dim"],
            [
              "active",
              "Активны",
              accounts.filter((a) => a.status === "active" && readyForActions(a)).length,
              "text-ok",
            ],
            [
              "warming_up",
              "Прогрев",
              accounts.filter((a) => a.status === "warming_up").length,
              "text-info",
            ],
            [
              "restricted",
              "Ограничены",
              accounts.filter((a) =>
                ["restricted", "shadow_banned"].includes(a.status),
              ).length,
              "text-warn",
            ],
            [
              "banned",
              "Блокированы",
              accounts.filter((a) => a.status === "banned").length,
              "text-danger",
            ],
            [
              "attention",
              "Внимание",
              accounts.filter(countAttention).length,
              "text-warn",
            ],
          ] as [string, string, number, string][]
        ).map(([key, label, count, color]) => (
          <button
            key={key}
            type="button"
            onClick={() => {
              setBuiltin(key);
              setSelectedView(null);
              chooseFilters({});
            }}
            className={`rounded-xl border bg-surface p-3 text-left transition-colors hover:border-accent/50 ${builtin === key && !selectedView ? "border-accent/45" : "border-border"}`}
          >
            <span className={`block text-xl font-semibold ${color}`}>
              {count}
            </span>
            <span className="text-xs text-fg-muted">{label}</span>
          </button>
        ))}
      </div>
      <div className="flex min-w-0 gap-3">
        {viewsOpen && (
          <aside className="hidden w-48 shrink-0 rounded-xl border border-border bg-surface/60 p-2 lg:block">
            <div className="mb-2 flex items-center justify-between px-2 py-1 text-xs font-semibold uppercase tracking-wide text-fg-muted">
              Представления{" "}
              <button
                type="button"
                onClick={() => setViewDialog({ name: "", filters })}
                aria-label="Сохранить представление"
              >
                <Plus className="size-4" />
              </button>
            </div>
            {builtins.map((item) => (
              <button
                key={item.key}
                type="button"
                onClick={() => {
                  setBuiltin(item.key);
                  setSelectedView(null);
                  chooseFilters({});
                }}
                className={`flex w-full items-center justify-between rounded-lg px-2 py-1.5 text-left text-xs ${builtin === item.key && !selectedView ? "bg-accent/15 text-accent-dim" : "text-fg-dim hover:bg-surface-2"}`}
              >
                <span className="truncate">{item.label}</span>
                <span className="ml-2 text-fg-muted">{item.count}</span>
              </button>
            ))}
            <div className="mt-4 mb-2 flex items-center justify-between px-2 text-xs font-semibold uppercase tracking-wide text-fg-muted">
              Сохранённые{" "}
              <button
                type="button"
                onClick={() => setViewDialog({ name: "", filters })}
                aria-label="Новое представление"
              >
                <Plus className="size-4" />
              </button>
            </div>
            {views.map((view) => (
              <div
                key={view.id}
                className={`group flex items-center rounded-lg ${selectedView === view.id ? "bg-accent/15 text-accent-dim" : "text-fg-dim hover:bg-surface-2"}`}
              >
                <button
                  type="button"
                  className="min-w-0 flex-1 truncate px-2 py-1.5 text-left text-xs"
                  onClick={() => {
                    setSelectedView(view.id);
                    setBuiltin("all");
                    chooseFilters(view.filters as Filters);
                  }}
                >
                  {view.name}
                </button>
                <span className="text-[11px] text-fg-muted">
                  {
                    accounts.filter((account) =>
                      matches(account, view.filters as Filters, experiments, devices),
                    ).length
                  }
                </span>
                <RowMenu
                  items={[
                    {
                      label: "Переименовать",
                      onSelect: () =>
                        setViewDialog({
                          id: view.id,
                          name: view.name,
                          filters: view.filters as Filters,
                        }),
                    },
                    {
                      label: "Изменить фильтры",
                      onSelect: () =>
                        setViewDialog({
                          id: view.id,
                          name: view.name,
                          filters: view.filters as Filters,
                        }),
                    },
                    {
                      label: "Дублировать",
                      onSelect: () =>
                        setViewDialog({
                          name: `${view.name} — копия`,
                          filters: view.filters as Filters,
                        }),
                    },
                    {
                      label: "Удалить",
                      danger: true,
                      onSelect: () => {
                        if (
                          window.confirm(
                            `Удалить представление «${view.name}»?`,
                          )
                        )
                          void accountWorkspaceApi
                            .deleteView(view.id)
                            .then(() => {
                              if (selectedView === view.id)
                                setSelectedView(null);
                              reloadWorkspace();
                            })
                            .catch(() => toast.error("Не удалось удалить"));
                      },
                    },
                  ]}
                />
              </div>
            ))}
            {!views.length && (
              <p className="px-2 text-xs text-fg-muted">
                Сохраните набор фильтров для быстрого доступа.
              </p>
            )}
          </aside>
        )}
        <div className="min-w-0 flex-1">
          <select
            className="mb-3 w-full rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm text-fg lg:hidden"
            aria-label="Представление аккаунтов"
            value={selectedView ? `view:${selectedView}` : `builtin:${builtin}`}
            onChange={(event) => {
              const [kind, id] = event.target.value.split(":");
              if (kind === "view") {
                const view = views.find((item) => item.id === id);
                if (view) {
                  setSelectedView(id);
                  setBuiltin("all");
                  chooseFilters(view.filters as Filters);
                }
              } else {
                setSelectedView(null);
                setBuiltin(id);
                chooseFilters({});
              }
            }}
          >
            {builtins.map((item) => (
              <option key={item.key} value={`builtin:${item.key}`}>
                {item.label} ({item.count})
              </option>
            ))}
            {views.map((view) => (
              <option key={view.id} value={`view:${view.id}`}>
                {view.name}
              </option>
            ))}
          </select>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <button
              className={`${smallButton} hidden lg:inline-flex`}
              type="button"
              onClick={() => setViewsOpen(!viewsOpen)}
              aria-label={
                viewsOpen ? "Скрыть представления" : "Показать представления"
              }
            >
              {viewsOpen ? (
                <ChevronLeft className="size-4" />
              ) : (
                <ChevronRight className="size-4" />
              )}
            </button>
            {PRIMARY.map(filterSelect)}
            <button
              type="button"
              onClick={() => setMoreFilters(!moreFilters)}
              className={smallButton}
            >
              <SlidersHorizontal className="mr-1 inline size-3.5" />
              Ещё фильтры
            </button>
            {moreFilters && MORE.map(filterSelect)}
            <button
              type="button"
              onClick={() => {
                chooseFilters({});
                setSearch("");
                setBuiltin("all");
                setSelectedView(null);
              }}
              className="px-2 text-xs text-fg-muted hover:text-fg"
            >
              Сбросить
            </button>
            <button
              type="button"
              onClick={() => setViewDialog({ name: "", filters })}
              className="ml-auto rounded-lg bg-accent/15 px-3 py-2 text-xs font-medium text-accent-dim hover:bg-accent/25"
            >
              <BookmarkPlus className="mr-1 inline size-3.5" />
              Сохранить вид
            </button>
          </div>
          {Object.entries(filters).some(([, value]) => value) && <div className="mb-3 flex flex-wrap gap-1.5">
            {Object.entries(filters).filter(([, value]) => value).map(([key, value]) =>
              <button key={key} type="button" className="rounded-md border border-accent/30 bg-accent/10 px-2 py-1 text-xs text-accent-dim hover:bg-accent/20"
                onClick={() => setFilter(key as FilterKey, "")}>
                {FILTER_LABEL[key as FilterKey]}: {key === "deviceIds" ? value!.split(",").map((id) => devices.find((item) => item.padCode === id)?.name || id).join(", ") : value} ×
              </button>)}
          </div>}
          <button type="button" onClick={() => setMonitorOpen(true)} className={`${smallButton} mb-3 inline-flex items-center gap-1.5`}>
            <MonitorSmartphone className="size-3.5" /> Общий экран устройств
          </button>
          <details className="mb-3 rounded-xl border border-border bg-surface/50 p-3">
            <summary className="cursor-pointer text-xs font-medium text-fg">
              Устройства: {scopedIds.length ? `выбрано ${scopedIds.length} · ${scopedAccounts} аккаунтов` : `все · ${accounts.length} аккаунтов`}
            </summary>
            <div className="mt-3 flex flex-wrap gap-2">
              {knownDeviceIds.map((id) => {
                const device = devices.find((item) => item.padCode === id);
                const count = accounts.filter((account) => deviceId(account) === id).length;
                const selected = scopedIds.includes(id);
                return <button key={id} type="button" onClick={() => toggleScope(id)}
                  aria-pressed={selected} className={`min-w-32 rounded-lg border px-3 py-2 text-left text-xs ${selected ? "border-accent bg-accent/15 text-fg" : "border-border bg-surface-2 text-fg-dim hover:border-accent/50"}`}>
                  <span className="flex items-center gap-2 font-medium"><span className={`size-2 rounded-full ${device?.status === "online" ? "bg-ok" : device?.status === "busy" ? "bg-warn" : device?.status === "error" ? "bg-danger" : "bg-fg-muted"}`} />{device?.name || id}</span>
                  <span className="mt-1 block text-fg-muted">{count} аккаунтов</span>
                </button>;
              })}
              {scopedIds.length > 0 && <button type="button" className={smallButton} onClick={() => { setFilters((old) => ({ ...old, deviceIds: undefined })); setSelectedView(null); }}>Все устройства</button>}
              {!knownDeviceIds.length && <p className="text-xs text-fg-muted">Устройства пока не привязаны.</p>}
            </div>
          </details>
          {deviceError && <p role="status" className="mb-3 rounded-lg border border-warn/30 bg-warn/5 px-3 py-2 text-xs text-warn">{deviceError}</p>}
          {tab === "all" && (
            <>
              <div className="mb-3 flex items-center justify-between gap-3 text-xs text-fg-muted">
                <span>
                  {loading ? "Загрузка…" : `${filtered.length} аккаунтов`}
                </span>
                <details className="relative">
                  <summary
                    className={`${smallButton} flex cursor-pointer items-center gap-1`}
                  >
                    <Columns3 className="size-3.5" />
                    Колонки
                  </summary>
                  <div className="absolute right-0 z-20 mt-2 w-48 rounded-xl border border-border bg-surface p-2 shadow-pop">
                    {(Object.keys(COLUMN_LABEL) as Column[]).map((key) => (
                      <label
                        key={key}
                        className="flex items-center gap-2 rounded px-2 py-1.5 text-xs text-fg-dim hover:bg-surface-2"
                      >
                        <input
                          type="checkbox"
                          checked={columns.includes(key)}
                          onChange={() =>
                            setColumns((old) =>
                              old.includes(key)
                                ? old.filter((item) => item !== key)
                                : [...old, key],
                            )
                          }
                        />
                        {COLUMN_LABEL[key]}
                      </label>
                    ))}
                  </div>
                </details>
              </div>
              {selected.length > 0 && (
                <div className="mb-3 flex flex-wrap items-center gap-2 rounded-xl border border-accent/35 bg-accent/10 p-2 text-xs text-fg">
                  <span className="px-2 font-medium">
                    Выбрано: {selected.length}
                  </span>
                  {(
                    [
                      ["campaign", "В кампанию"],
                      ["geo", "Гео"],
                      ["theme", "Тематика"],
                      ["device", "Устройство"],
                      ["proxy", "Прокси"],
                      ["status", "Статус"],
                      ["tags", "Добавить теги"],
                      ["experiment", "В эксперимент"],
                      ["operator", "Оператор"],
                    ] as [BulkKind, string][]
                  ).map(([kind, label]) => (
                    <button
                      key={kind}
                      type="button"
                      onClick={() => {
                        setBulk(kind);
                        setBulkValue("");
                      }}
                      className={smallButton}
                    >
                      {label}
                    </button>
                  ))}
                  <button
                    type="button"
                    onClick={() => setSelected([])}
                    aria-label="Снять выбор"
                  >
                    <X className="size-4" />
                  </button>
                </div>
              )}
              <TableShell>
                <Table className="min-w-[1050px]">
                  <thead>
                    <tr>
                      <Th>
                        <span className="inline-flex items-center gap-1.5">
                          <input
                            type="checkbox"
                            aria-label="Выбрать страницу"
                            checked={
                              pageItems.length > 0 &&
                              pageItems.every((a) => selected.includes(a.id))
                            }
                            onChange={(e) =>
                              setSelected((old) =>
                                e.target.checked
                                  ? [
                                      ...new Set([
                                        ...old,
                                        ...pageItems.map((a) => a.id),
                                      ]),
                                    ]
                                  : old.filter(
                                      (id) => !pageItems.some((a) => a.id === id),
                                    ),
                              )
                            }
                          />
                          <HeaderHint description="Выбрать все аккаунты на текущей странице для массовых действий." />
                        </span>
                      </Th>
                      <Th>
                        <span className="inline-flex items-center gap-1.5">
                          Аккаунт
                          <HeaderHint description="Профиль и площадка. Нажмите на аккаунт, чтобы открыть его обзор." />
                        </span>
                      </Th>
                      {columns.map((key) => (
                        <Th key={key}>
                          <span className="inline-flex items-center gap-1.5">
                            {COLUMN_LABEL[key]}
                            <HeaderHint description={COLUMN_DESCRIPTION[key]} />
                          </span>
                        </Th>
                      ))}
                      <Th>
                        <span className="inline-flex items-center gap-1.5">
                          Действия
                          <HeaderHint description="Открыть обзор, изменить аккаунт, проверить вход или выполнить другие доступные действия." />
                        </span>
                      </Th>
                    </tr>
                  </thead>
                  <tbody>
                    {pageItems.map((account) => {
                      const c = account.classification ?? {};
                      const host = proxyHost(account.proxy);
                      return (
                        <Tr key={account.id}>
                          <Td>
                            <input
                              type="checkbox"
                              aria-label={`Выбрать ${account.username}`}
                              checked={selected.includes(account.id)}
                              onChange={() =>
                                setSelected((old) =>
                                  old.includes(account.id)
                                    ? old.filter((id) => id !== account.id)
                                    : [...old, account.id],
                                )
                              }
                            />
                          </Td>
                          <Td>
                            <button
                              type="button"
                              className="flex items-center gap-2 text-left"
                              onClick={() =>
                                setDrawer({ kind: "account", id: account.id })
                              }
                            >
                              <Avatar
                                name={account.username}
                                src={account.avatarUrl}
                                size="sm"
                              />
                              <span className="min-w-0">
                                <span className="flex max-w-40 items-center gap-1.5 truncate font-medium text-fg">
                                  {account.username}
                                  {account.platform === "instagram" ? (
                                    <Instagram className="size-3.5 shrink-0 text-fg-muted" />
                                  ) : (
                                    <Music2 className="size-3.5 shrink-0 text-fg-muted" />
                                  )}
                                </span>
                                <span className="text-[11px] text-fg-muted">
                                  {account.platform} · ID{" "}
                                  {account.id.slice(0, 8)}
                                </span>
                                {profileTaskId === account.id && (
                                  <span className="block text-[11px] text-accent">
                                    Меняем профиль…
                                  </span>
                                )}
                              </span>
                            </button>
                          </Td>
                          {columns.map((key) => (
                            <Td
                              key={key}
                              className="whitespace-nowrap text-xs text-fg-dim"
                            >
                              {key === "status" ? (
                                <span title={account.vmosLoginError || undefined}>
                                  <AccountStatusBadge
                                    status={account.status}
                                    hasSession={
                                      account.publishVia === "vmos"
                                        ? account.hasVmosLogin ||
                                          account.hasVmosManualLogin
                                        : account.hasSession
                                    }
                                    warmupUntil={account.warmupUntil}
                                    vmosLoginState={account.vmosLoginState}
                                  />
                                </span>
                              ) : key === "geo" ? (
                                [c.geoCountry, c.geoCity || c.geoRegion]
                                  .filter(Boolean)
                                  .join(" · ") || "—"
                              ) : key === "theme" ? (
                                c.theme || "—"
                              ) : key === "campaign" ? (
                                c.campaign ? (
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setBuiltin("all");
                                      chooseFilters({ campaign: c.campaign! });
                                    }}
                                    className="rounded-md bg-white/5 px-2 py-1 hover:text-fg"
                                  >
                                    {c.campaign}
                                  </button>
                                ) : (
                                  "—"
                                )
                              ) : key === "device" ? (
                                deviceId(account) ? (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setDrawer({
                                        kind: "device",
                                        id: deviceId(account),
                                      })
                                    }
                                    className="text-left hover:text-accent"
                                  >
                                    <span className="flex items-center gap-1.5">
                                      <span className={`size-1.5 shrink-0 rounded-full ${devices.find((item) => item.padCode === deviceId(account))?.status === "online" ? "bg-ok" : devices.find((item) => item.padCode === deviceId(account))?.status === "busy" ? "bg-warn" : devices.find((item) => item.padCode === deviceId(account))?.status === "error" ? "bg-danger" : "bg-fg-muted"}`} />
                                      {devices.find((item) => item.padCode === deviceId(account))?.name || c.deviceName || deviceId(account)}
                                    </span>
                                    <span className="block max-w-28 truncate text-[11px] text-fg-muted">
                                      {devices.find((item) => item.padCode === deviceId(account))?.model || c.deviceModel || c.deviceType || "Модель не указана"}
                                    </span>
                                  </button>
                                ) : (
                                  "—"
                                )
                              ) : key === "publisher" ? (
                                account.publishVia
                              ) : key === "proxy" ? (
                                host ? (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      setDrawer({ kind: "proxy", id: host })
                                    }
                                    className="text-left hover:text-accent"
                                  >
                                    <span className="block">
                                      {c.networkType || "Прокси"}{" "}
                                      {sharedCounts[host] > 1 && (
                                        <span
                                          className="text-warn"
                                          title={`Используют ${sharedCounts[host]} аккаунта`}
                                        >
                                          {" "}
                                          · Общий ×{sharedCounts[host]}
                                        </span>
                                      )}
                                    </span>
                                    <span className="text-[11px] text-fg-muted">
                                      {c.externalIp || host}
                                    </span>
                                  </button>
                                ) : (
                                  "—"
                                )
                              ) : key === "lastPost" ? (
                                activity[account.id]?.lastPostAt ? (
                                  formatDateTime(
                                    activity[account.id].lastPostAt!,
                                  )
                                ) : (
                                  "—"
                                )
                              ) : key === "views" || key === "likes" || key === "comments" || key === "shares" ? (
                                <span title={activity[account.id]?.measuredPostCount
                                  ? `Метрики по ${activity[account.id].measuredPostCount} из ${activity[account.id].postCount} публикаций${activity[account.id].metricsUpdatedAt ? `; обновлены ${formatDateTime(activity[account.id].metricsUpdatedAt!)}` : "; время последнего обновления неизвестно"}`
                                  : "Метрики публикаций ещё не получены"}>
                                  {activity[account.id]?.[key]?.toLocaleString("ru-RU") ?? "—"}
                                </span>
                              ) : (
                                <span className="flex items-center gap-1">
                                  {(c.tags ?? []).slice(0, 2).map((tag) => (
                                    <span
                                      key={tag}
                                      className="rounded bg-white/5 px-1.5 py-0.5 text-[11px]"
                                    >
                                      {tag}
                                    </span>
                                  ))}
                                  {(c.tags?.length ?? 0) > 2 && (
                                    <button
                                      type="button"
                                      title={c.tags?.join(", ")}
                                      onClick={() =>
                                        setDrawer({
                                          kind: "account",
                                          id: account.id,
                                        })
                                      }
                                    >
                                      +{c.tags!.length - 2}
                                    </button>
                                  )}
                                </span>
                              )}
                            </Td>
                          ))}
                          <Td>
                            <RowMenu
                              items={[
                                {
                                  label: "Открыть обзор",
                                  onSelect: () =>
                                    setDrawer({
                                      kind: "account",
                                      id: account.id,
                                    }),
                                },
                                {
                                  label: "Изменить",
                                  onSelect: () => onEdit(account),
                                },
                                {
                                  label: account.publishVia === "vmos"
                                    ? "Проверить на телефоне" : "Проверить сессию",
                                  onSelect: () => onCheck(account),
                                },
                                {
                                  label: "Ручной вход",
                                  onSelect: () => onManualLogin(account),
                                },
                                ...(account.platform === "tiktok"
                                  ? [
                                      {
                                        label: "Коды из почты",
                                        onSelect: () => onMailbox(account),
                                      },
                                    ]
                                  : []),
                                ...(account.vmosPadCode
                                  ? [
                                      {
                                        label: "Открыть в телефоне",
                                        onSelect: () => openAccountPhone(account.id),
                                      },
                                      {
                                        label: "Телефон VMOS",
                                        onSelect: () => onPhone(account),
                                      },
                                    ]
                                  : []),
                                {
                                  label:
                                    "\u0412\u0441\u0442\u0430\u0432\u0438\u0442\u044c \u043a\u0443\u043a\u0438",
                                  onSelect: () => onCookies(account),
                                },
                                ...(account.status === "warming_up"
                                  ? [
                                      {
                                        label:
                                          "\u0421\u043d\u044f\u0442\u044c \u0441 \u043f\u0440\u043e\u0433\u0440\u0435\u0432\u0430",
                                        onSelect: () => onEndWarmup(account),
                                      },
                                    ]
                                  : []),
                                {
                                  label:
                                    account.status === "paused"
                                      ? "Возобновить"
                                      : "Пауза",
                                  onSelect: () => onPause(account),
                                },
                                {
                                  label: "Удалить",
                                  danger: true,
                                  onSelect: () => onDelete(account),
                                },
                              ]}
                            />
                          </Td>
                        </Tr>
                      );
                    })}
                  </tbody>
                </Table>
                {!pageItems.length && (
                  <div className="px-6 py-14 text-center text-sm text-fg-muted">
                    {loading
                      ? "Загружаем аккаунты…"
                      : "По выбранным условиям аккаунтов нет."}
                  </div>
                )}
              </TableShell>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <Pagination
                  page={page}
                  perPage={perPage}
                  total={filtered.length}
                  onPage={setPage}
                  itemNoun={["аккаунт", "аккаунта", "аккаунтов"]}
                />
                <select
                  value={perPage}
                  onChange={(e) => {
                    setPerPage(Number(e.target.value));
                    setPage(1);
                  }}
                  className="rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm text-fg outline-none focus:border-accent"
                  aria-label="Аккаунтов на странице"
                >
                  <option value={25}>25 на странице</option>
                  <option value={50}>50 на странице</option>
                  <option value={100}>100 на странице</option>
                </select>
              </div>
            </>
          )}
          {tab === "groups" && (
            <>
              <p className="mb-3 text-xs text-fg-muted">
                Группы — это сохранённые наборы фильтров. Аккаунт может входить
                сразу в несколько групп; его данные и привязки при этом не
                меняются. Создайте группу через «Сохранить вид».
              </p>
              {renderCards(
                views.map((view) => [
                  view.name,
                  accounts.filter((account) =>
                    matches(account, view.filters as Filters, experiments, devices),
                  ),
                ]),
                "group",
              )}
            </>
          )}
          {tab === "campaigns" &&
            renderCards(
              grouping(
                accounts.filter((a) => a.classification?.campaign),
                (a) => a.classification?.campaign || "",
              ),
              "campaign",
            )}
          {tab === "by_device" && renderGroupedAccounts("device")}
          {tab === "by_campaign" && renderGroupedAccounts("campaign")}
          {tab === "by_geo" && renderGroupedAccounts("geo")}
          {tab === "by_status" && renderGroupedAccounts("status")}
          {tab === "proxies" && renderCards(shared, "proxy")}
          {tab === "experiments" && (
            <div>
              <div className="mb-3 flex justify-end">
                <Button
                  variant="primary"
                  icon={<Plus className="size-4" />}
                  onClick={() => setExperimentName("")}
                >
                  Новый эксперимент
                </Button>
              </div>
              <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                {experiments.map((item) => (
                  <div key={item.id} className="card p-4">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <h3 className="truncate font-medium text-fg">
                          {item.name}
                        </h3>
                        <p className="mt-1 text-xs text-fg-muted">
                          {item.members.length} аккаунтов
                        </p>
                      </div>
                      <Badge
                        tone={
                          item.status === "running"
                            ? "ok"
                            : item.status === "paused"
                              ? "warn"
                              : "neutral"
                        }
                      >
                        {item.status}
                      </Badge>
                    </div>
                    <div className="mt-3 flex flex-wrap gap-1.5">
                      {[...new Set(item.members.map((m) => m.arm))].map(
                        (arm) => (
                          <span
                            key={arm}
                            className="rounded bg-white/5 px-2 py-1 text-xs text-fg-dim"
                          >
                            {arm}:{" "}
                            {item.members.filter((m) => m.arm === arm).length}
                          </span>
                        ),
                      )}
                    </div>
                    <div className="mt-4 flex gap-2">
                      <button
                        type="button"
                        className={smallButton}
                        onClick={() => {
                          setBuiltin("all");
                          chooseFilters({ experiment: item.name });
                        }}
                      >
                        Показать аккаунты
                      </button>
                      <select
                        value={item.status}
                        onChange={(e) =>
                          void accountWorkspaceApi
                            .updateExperiment({
                              ...item,
                              status: e.target
                                .value as AccountExperiment["status"],
                            })
                            .then(reloadWorkspace)
                            .catch(() =>
                              toast.error("Не удалось изменить статус"),
                            )
                        }
                        className={smallButton}
                        aria-label={`Статус ${item.name}`}
                      >
                        <option value="draft">Черновик</option>
                        <option value="running">Запущен</option>
                        <option value="paused">Пауза</option>
                        <option value="completed">Завершён</option>
                      </select>
                    </div>
                  </div>
                ))}
                {!experiments.length && (
                  <div className="card col-span-full px-6 py-12 text-center text-sm text-fg-muted">
                    Создайте эксперимент и распределите аккаунты по веткам через
                    массовые действия.
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      {monitorOpen && <DeviceMonitor devices={devices} accounts={accounts} selectedIds={scopedIds}
        onToggleSelection={toggleScope} onClose={() => setMonitorOpen(false)}
        onOpenDevice={(id) => { setMonitorOpen(false); setDrawer({ kind: "device", id }); }} />}
      {drawer && (
        <div
          className="fixed inset-0 z-40 flex justify-end bg-black/55"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setDrawer(null);
          }}
        >
          <section
            role="dialog"
            aria-label="Обзор"
            className="flex h-full w-full max-w-[420px] flex-col border-l border-border bg-bg shadow-pop"
          >
            <div className="flex items-center justify-between border-b border-border px-5 py-4">
              <h2 className="font-semibold text-fg">
                {drawer.kind === "account"
                  ? "Обзор аккаунта"
                  : drawer.kind === "device"
                    ? "Устройство"
                    : "Прокси"}
              </h2>
              <button
                type="button"
                onClick={() => setDrawer(null)}
                aria-label="Закрыть"
              >
                <X className="size-5 text-fg-muted" />
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto p-5">
              {drawer.kind === "account" && currentAccount && (
                <>
                  <div className="flex items-center gap-3">
                    <Avatar
                      name={currentAccount.username}
                      src={currentAccount.avatarUrl}
                    />
                    <div>
                      <p className="font-semibold">{currentAccount.username}</p>
                      <p className="text-xs text-fg-muted">
                        {currentAccount.platform}
                      </p>
                    </div>
                    <AccountStatusBadge
                      status={currentAccount.status}
                      hasSession={
                        currentAccount.publishVia === "vmos"
                          ? currentAccount.hasVmosLogin ||
                            currentAccount.hasVmosManualLogin
                          : currentAccount.hasSession
                      }
                      vmosLoginState={currentAccount.vmosLoginState}
                    />
                  </div>
                  {currentAccount.vmosPadCode && ['tiktok', 'instagram'].includes(currentAccount.platform) && (
                    <a href={accountPhonePath(currentAccount.id)} target="_blank" rel="noopener noreferrer"
                      className={`${smallButton} mt-4 flex w-full items-center justify-center gap-2`}>
                      <Smartphone className="size-4" /> Открыть в телефоне
                    </a>
                  )}
                  {currentAccount.publishVia === "vmos" && (
                    <p className="mt-3 text-xs text-fg-muted">
                      Телефон: {currentAccount.vmosLoginError ||
                        (currentAccount.vmosLoginCheckedAt
                          ? `проверен ${formatDateTime(currentAccount.vmosLoginCheckedAt)}`
                          : "ещё не проверен автоматически")}
                    </p>
                  )}
                  <div className="mt-5 flex items-center justify-between">
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-fg-muted">
                      Классификация
                    </h3>
                    <button
                      type="button"
                      onClick={() =>
                        setEditingClassification(!editingClassification)
                      }
                      className="text-xs text-accent"
                    >
                      {editingClassification ? "Отмена" : "Изменить"}
                    </button>
                  </div>
                  {editingClassification ? (
                    <div className="mt-3 space-y-3">
                      {(
                        [
                          ["geoCountry", "Страна"],
                          ["geoRegion", "Регион"],
                          ["geoCity", "Город"],
                          ["theme", "Тематика"],
                          ["campaign", "Кампания"],
                          ["deviceType", "Тип устройства"],
                          ["deviceId", "ID устройства"],
                          ["deviceProvider", "Провайдер устройства"],
                          ["deviceName", "Название устройства"],
                          ["deviceModel", "Модель устройства"],
                          ["deviceAndroidVersion", "Версия Android"],
                          ["networkType", "Тип сети"],
                          ["proxyId", "ID прокси"],
                          ["externalIp", "Внешний IP"],
                          ["language", "Язык"],
                          ["monetization", "Монетизация"],
                          ["accountSource", "Источник аккаунта"],
                          ["operator", "Оператор"],
                        ] as [keyof AccountClassification, string][]
                      ).map(([key, label]) => (
                        <label key={key} className="block text-xs text-fg-dim">
                          {label}
                          <input
                            value={String(classification[key] ?? "")}
                            onChange={(e) =>
                              setClassification((old) => ({
                                ...old,
                                [key]: e.target.value || null,
                              }))
                            }
                            className={`mt-1 ${inputClass}`}
                          />
                        </label>
                      ))}
                      <label className="block text-xs text-fg-dim">
                        Теги через запятую
                        <input
                          value={tagsText}
                          onChange={(e) => setTagsText(e.target.value)}
                          className={`mt-1 ${inputClass}`}
                        />
                      </label>
                      <label className="flex items-center gap-2 text-xs text-fg-dim">
                        <input
                          type="checkbox"
                          checked={Boolean(classification.favorite)}
                          onChange={(e) =>
                            setClassification((old) => ({
                              ...old,
                              favorite: e.target.checked,
                            }))
                          }
                        />
                        Избранное
                      </label>
                      <Button
                        variant="primary"
                        loading={saving}
                        onClick={saveClassification}
                      >
                        Сохранить
                      </Button>
                    </div>
                  ) : (
                    <dl className="mt-3 space-y-2 text-xs">
                      {(
                        [
                          [
                            "Гео",
                            [
                              currentAccount.classification?.geoCountry,
                              currentAccount.classification?.geoCity,
                            ]
                              .filter(Boolean)
                              .join(" · "),
                          ],
                          ["Тематика", currentAccount.classification?.theme],
                          ["Кампания", currentAccount.classification?.campaign],
                          ["Устройство", deviceId(currentAccount)],
                          ["Публикатор", currentAccount.publishVia],
                          ["Сеть", currentAccount.classification?.networkType],
                          ["Прокси", proxyHost(currentAccount.proxy)],
                          ["Язык", currentAccount.classification?.language],
                          [
                            "Монетизация",
                            currentAccount.classification?.monetization,
                          ],
                          [
                            "Источник",
                            currentAccount.classification?.accountSource,
                          ],
                          ["Оператор", currentAccount.classification?.operator],
                        ] as [string, string | undefined | null][]
                      ).map(([label, value]) => (
                        <div
                          key={label}
                          className="flex justify-between gap-3 border-b border-border-soft py-1.5"
                        >
                          <dt className="text-fg-muted">{label}</dt>
                          <dd className="text-right text-fg">{value || "—"}</dd>
                        </div>
                      ))}
                    </dl>
                  )}
                  <h3 className="mt-6 text-xs font-semibold uppercase tracking-wide text-fg-muted">
                    Результаты
                  </h3>
                  <div className="mt-3 grid grid-cols-2 gap-2 text-xs">
                    <div className="card p-3">
                      Последний пост
                      <br />
                      <strong>
                        {activity[currentAccount.id]?.lastPostAt
                          ? formatDateTime(
                              activity[currentAccount.id].lastPostAt!,
                            )
                          : "—"}
                      </strong>
                    </div>
                    {(["views", "likes", "comments", "shares"] as const).map((metric) => (
                      <div className="card p-3" key={metric}>
                        {COLUMN_LABEL[metric]}<br />
                        <strong>{activity[currentAccount.id]?.[metric]?.toLocaleString("ru-RU") ?? "Нет данных"}</strong>
                      </div>
                    ))}
                  </div>
                  <p className="mt-2 text-xs text-fg-muted">
                    Сохранённые показатели по {activity[currentAccount.id]?.measuredPostCount ?? 0} из {activity[currentAccount.id]?.postCount ?? 0} опубликованных роликов.
                    {activity[currentAccount.id]?.metricsUpdatedAt
                      ? ` Последний сбор: ${formatDateTime(activity[currentAccount.id].metricsUpdatedAt!)}.`
                      : " Время последнего сбора неизвестно."}
                  </p>
                  <h3 className="mt-6 text-xs font-semibold uppercase tracking-wide text-fg-muted">
                    Эксперименты
                  </h3>
                  <div className="mt-2 flex flex-wrap gap-1">
                    {experiments
                      .filter((item) =>
                        item.members.some(
                          (m) => m.accountId === currentAccount.id,
                        ),
                      )
                      .map((item) => (
                        <Badge key={item.id} dot={false}>
                          {item.name}
                        </Badge>
                      ))}
                    {!experiments.some((item) =>
                      item.members.some(
                        (m) => m.accountId === currentAccount.id,
                      ),
                    ) && <span className="text-xs text-fg-muted">Нет</span>}
                  </div>
                  <h3 className="mt-6 text-xs font-semibold uppercase tracking-wide text-fg-muted">
                    Теги
                  </h3>
                  <div className="mt-2 flex flex-wrap gap-1">
                    {currentAccount.classification?.tags?.map((tag) => (
                      <Badge key={tag} dot={false}>
                        {tag}
                      </Badge>
                    ))}
                  </div>
                  <button
                    type="button"
                    onClick={() => onEdit(currentAccount)}
                    className={`${smallButton} mt-6 w-full`}
                  >
                    Открыть полную карточку
                  </button>
                </>
              )}
              {drawer.kind === "device" && (
                <DeviceOverview
                  key={drawer.id}
                  device={devices.find((item) => item.padCode === drawer.id)}
                  accounts={accounts.filter((item) => deviceId(item) === drawer.id)}
                  onAccount={(id) => setDrawer({ kind: "account", id })}
                  onPhone={onPhone}
                />
              )}
              {drawer.kind === "proxy" && (
                <>
                  <h3 className="mb-1 font-medium text-fg">{drawer.id}</h3>
                  <p className="mb-4 text-xs text-fg-muted">
                    Текущие аккаунты: {sharedCounts[drawer.id] ?? 0}
                  </p>
                  {accounts
                    .filter((a) => proxyHost(a.proxy) === drawer.id)
                    .map((a) => (
                      <button
                        key={a.id}
                        type="button"
                        onClick={() => setDrawer({ kind: "account", id: a.id })}
                        className="mb-2 block w-full rounded-lg border border-border p-3 text-left text-sm hover:border-accent/50"
                      >
                        {a.username}
                      </button>
                    ))}
                  <h4 className="mt-6 mb-2 text-xs font-semibold uppercase text-fg-muted">
                    История привязок
                  </h4>
                  {proxyHistory.map((row) => (
                    <p
                      key={row.username}
                      className="border-b border-border-soft py-2 text-xs"
                    >
                      {row.username} · {formatDateTime(row.lastUsedAt)}
                    </p>
                  ))}
                  {!proxyHistory.length && (
                    <p className="text-xs text-fg-muted">
                      Ранние привязки не содержат IP и не могут быть
                      восстановлены.
                    </p>
                  )}
                </>
              )}
            </div>
          </section>
        </div>
      )}
      {experimentName !== null && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <form
            role="dialog"
            aria-label="New experiment"
            className="card w-full max-w-sm p-5"
            onSubmit={(event) => {
              event.preventDefault();
              if (!experimentName.trim()) return;
              void accountWorkspaceApi
                .createExperiment(experimentName.trim())
                .then(() => {
                  setExperimentName(null);
                  reloadWorkspace();
                  toast.success("Experiment created");
                })
                .catch((error) =>
                  toast.error(
                    "Could not create experiment",
                    error instanceof Error ? error.message : undefined,
                  ),
                );
            }}
          >
            <h2 className="mb-3 font-semibold">New experiment</h2>
            <input
              autoFocus
              className={inputClass}
              value={experimentName}
              onChange={(event) => setExperimentName(event.target.value)}
              placeholder="Experiment name"
              maxLength={120}
            />
            <p className="mt-2 text-xs text-fg-muted">
              Assign accounts to A/B groups after creation.
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                className={smallButton}
                onClick={() => setExperimentName(null)}
              >
                Cancel
              </button>
              <Button variant="primary" type="submit">
                Create
              </Button>
            </div>
          </form>
        </div>
      )}
      {viewDialog && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div
            role="dialog"
            aria-label="Сохранить представление"
            className="card max-h-[85vh] w-full max-w-lg overflow-y-auto p-5"
          >
            <h2 className="mb-3 font-semibold">
              {viewDialog.id
                ? "Изменить представление"
                : "Сохранить представление"}
            </h2>
            <input
              autoFocus
              className={inputClass}
              value={viewDialog.name}
              onChange={(e) =>
                setViewDialog({ ...viewDialog, name: e.target.value })
              }
              placeholder="Название, например US Gaming · MW4"
            />
            {viewFilterControls}
            <p className="mt-2 text-xs text-fg-muted">
              Фильтров:{" "}
              {Object.values(viewDialog.filters).filter(Boolean).length}
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <button
                className={smallButton}
                onClick={() => setViewDialog(null)}
              >
                Отмена
              </button>
              <Button variant="primary" onClick={saveView}>
                Сохранить
              </Button>
            </div>
          </div>
        </div>
      )}
      {bulk && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div
            role="dialog"
            aria-label="Массовое действие"
            className="card w-full max-w-sm p-5"
          >
            <h2 className="mb-1 font-semibold">
              {
                (
                  {
                    campaign: "Назначить кампанию",
                    device: "Назначить устройство VMOS",
                    proxy: "Назначить прокси",
                    status: "Изменить статус",
                    tags: "Добавить теги",
                    experiment: "Добавить в эксперимент",
                    operator: "Назначить оператора",
                  } as Record<BulkKind, string>
                )[bulk]
              }
            </h2>
            <p className="mb-4 text-xs text-fg-muted">
              Выбрано {selected.length} аккаунтов. Изменится только это поле.
            </p>
            {bulk === "status" ? (
              <select
                className={inputClass}
                value={bulkValue}
                onChange={(e) => setBulkValue(e.target.value)}
              >
                <option value="">Выберите статус</option>
                {["active", "paused", "warming_up", "restricted", "banned"].map(
                  (v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ),
                )}
              </select>
            ) : bulk === "experiment" ? (
              <>
                <select
                  className={inputClass}
                  value={bulkValue}
                  onChange={(e) => setBulkValue(e.target.value)}
                >
                  <option value="">Выберите эксперимент</option>
                  {experiments.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
                <input
                  className={`${inputClass} mt-2`}
                  value={bulkArm}
                  onChange={(e) => setBulkArm(e.target.value)}
                  placeholder="Ветка A / B / Control"
                />
              </>
            ) : (
              <input
                className={inputClass}
                type={bulk === "proxy" ? "password" : "text"}
                value={bulkValue}
                onChange={(e) => setBulkValue(e.target.value)}
                placeholder={
                  bulk === "tags"
                    ? "fresh, gaming"
                    : bulk === "device"
                      ? "ID телефона VMOS"
                      : "Введите значение"
                }
              />
            )}
            {bulk === "device" && (
              <p className="mt-2 text-xs text-warn">
                Ограничение VMOS: максимум три аккаунта на телефон, прокси на
                одном телефоне должен совпадать.
              </p>
            )}
            <div className="mt-5 flex justify-end gap-2">
              <button className={smallButton} onClick={() => setBulk(null)}>
                Отмена
              </button>
              <Button variant="primary" loading={saving} onClick={runBulk}>
                Применить
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
