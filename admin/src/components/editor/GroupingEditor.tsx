'use client';

import { useCallback, useEffect, useState } from 'react';
import { Button, Input, Spinner, ErrorState, Badge, ConfirmDialog } from '@/components/ui';

/**
 * Product variation group editor (tab «Групування»).
 *
 * Self-contained: loads and mutates the group through the product-centric
 * grouping API (`/products/{pid}/grouping/...`). The current product is the
 * entry point — the API returns the group this product belongs to, not a
 * global catalogue of groups.
 *
 * Operations: create group, search & add existing products, remove a product
 * from the group (the product itself stays in the catalogue), set the main
 * variant, reorder members, rename and delete the group. Deleting a group
 * removes only the grouping — never the products.
 */

type Member = {
  product_id: number;
  sort_order: number;
  is_main: boolean;
  name?: string;
  sku?: string | null;
  price?: number | null;
};

type GroupState = { id: number; name: string; main_variant_id: number | null };

type SearchRow = { id: number; name: string; sku?: string | null; price?: number | null };

function token(): string {
  if (typeof window === 'undefined') return '';
  return localStorage.getItem('admin_token') || localStorage.getItem('auth_token') || '';
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(token() ? { Authorization: 'Bearer ' + token() } : {}),
    },
    // Grouping DELETE endpoints require a JSON body — always send one when
    // the caller passes it (including `{}`).
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    const detail =
      typeof (data as any)?.detail === 'string' ? (data as any).detail : `HTTP ${res.status}`;
    throw new Error(detail);
  }
  return data as T;
}

const fmtPrice = (kop: number | null | undefined): string =>
  kop === null || kop === undefined ? '—' : `${(kop / 100).toLocaleString('uk-UA')} ₴`;

export default function GroupingEditor({ productId }: { productId: number }) {
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState('');
  const [group, setGroup] = useState<GroupState | null>(null);
  const [members, setMembers] = useState<Member[]>([]);
  const [busy, setBusy] = useState(false);
  const [actionErr, setActionErr] = useState('');
  const [okMsg, setOkMsg] = useState('');

  // Create-group form.
  const [newName, setNewName] = useState('');
  const [picked, setPicked] = useState<SearchRow[]>([]);
  const [newMainId, setNewMainId] = useState<number | null>(null);

  // Shared product search (create mode and "add to group" mode).
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<SearchRow[]>([]);
  const [searching, setSearching] = useState(false);

  // Rename.
  const [renameValue, setRenameValue] = useState('');

  // Confirm dialogs: 'delete-group' or { remove: productId }.
  const [confirm, setConfirm] = useState<null | 'delete-group' | { remove: number }>(null);

  /* ── Data loading ─────────────────────────────────────────────────── */

  const loadMemberInfo = useCallback(
    async (ids: number[]): Promise<Record<number, Partial<Member>>> => {
      const entries = await Promise.all(
        ids.map(async (id) => {
          try {
            const d = await req<any>('GET', `/products/${id}`);
            return [
              id,
              { name: d?.product?.name ?? `#${id}`, sku: d?.product?.sku, price: d?.product?.price },
            ] as const;
          } catch {
            return [id, { name: `#${id}` } as const];
          }
        }),
      );
      return Object.fromEntries(entries);
    },
    [],
  );

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setErr('');
      const st = await req<{
        group_id: number | null;
        group_name: string | null;
        main_variant_id: number | null;
      }>('GET', `/products/${productId}/grouping/status`);
      if (!st.group_id) {
        setGroup(null);
        setMembers([]);
        setRenameValue('');
        return;
      }
      const d = await req<any>('GET', `/products/${productId}/grouping/groups/${st.group_id}`);
      const g = d.group;
      setGroup({ id: g.id, name: g.group_name, main_variant_id: g.main_variant_id });
      setRenameValue(g.group_name);
      const raw: any[] = d.members ?? [];
      const info = await loadMemberInfo(raw.map((m) => m.product_id));
      setMembers(
        raw
          .map((m) => ({
            product_id: m.product_id as number,
            sort_order: (m.sort_order ?? 0) as number,
            is_main: !!m.is_main,
            name: info[m.product_id]?.name,
            sku: info[m.product_id]?.sku,
            price: info[m.product_id]?.price,
          }))
          .sort((a, b) => a.sort_order - b.sort_order || a.product_id - b.product_id),
      );
    } catch (e: any) {
      setErr(e.message || 'Помилка завантаження групи');
    } finally {
      setLoading(false);
    }
  }, [productId, loadMemberInfo]);

  useEffect(() => {
    load();
  }, [load]);

  const flash = (msg: string) => {
    setOkMsg(msg);
    setTimeout(() => setOkMsg(''), 3000);
  };

  /* ── Product search ───────────────────────────────────────────────── */

  const runSearch = useCallback(async () => {
    const q = query.trim();
    if (!q) {
      setResults([]);
      return;
    }
    setSearching(true);
    try {
      const d = await req<{ items: SearchRow[] }>(
        'GET',
        `/products?search=${encodeURIComponent(q)}&per_page=8`,
      );
      // Hide the current product, current members and already-picked rows —
      // they cannot be (re-)added.
      const exclude = new Set<number>([
        productId,
        ...members.map((m) => m.product_id),
        ...picked.map((p) => p.id),
      ]);
      setResults((d.items || []).filter((i) => !exclude.has(i.id)));
    } catch {
      setResults([]);
    } finally {
      setSearching(false);
    }
  }, [query, members, picked, productId]);

  /* ── Group actions ────────────────────────────────────────────────── */

  const createGroup = async () => {
    const name = newName.trim();
    if (!name) {
      setActionErr('Вкажіть назву групи');
      return;
    }
    const memberIds = [productId, ...picked.map((p) => p.id).filter((id) => id !== productId)];
    const mainId = newMainId ?? productId;
    if (!memberIds.includes(mainId)) {
      setActionErr('Оберіть головний товар серед учасників групи');
      return;
    }
    setBusy(true);
    setActionErr('');
    try {
      await req('POST', `/products/${productId}/grouping/groups`, {
        group_name: name,
        member_ids: memberIds,
        main_variant_id: mainId,
      });
      setNewName('');
      setPicked([]);
      setNewMainId(null);
      setQuery('');
      setResults([]);
      flash('Групу створено.');
      await load();
    } catch (e: any) {
      setActionErr(e.message || 'Помилка створення групи');
    } finally {
      setBusy(false);
    }
  };

  const renameGroup = async () => {
    if (!group) return;
    const name = renameValue.trim();
    if (!name || name === group.name) return;
    setBusy(true);
    setActionErr('');
    try {
      await req('PUT', `/products/${productId}/grouping/groups/${group.id}/name`, {
        group_name: name,
      });
      flash('Назву групи змінено.');
      await load();
    } catch (e: any) {
      setActionErr(e.message || 'Помилка перейменування');
    } finally {
      setBusy(false);
    }
  };

  const setMain = async (memberProductId: number) => {
    if (!group) return;
    setBusy(true);
    setActionErr('');
    try {
      // The "main" endpoint takes the new main variant as the product in the
      // URL path (product-centric API), so call it with the member's id.
      await req('PUT', `/products/${memberProductId}/grouping/groups/${group.id}/main`);
      flash('Головний варіант змінено.');
      await load();
    } catch (e: any) {
      setActionErr(e.message || 'Помилка зміни головного варіанту');
    } finally {
      setBusy(false);
    }
  };

  const moveMember = async (index: number, dir: -1 | 1) => {
    if (!group) return;
    const target = index + dir;
    if (target < 0 || target >= members.length) return;
    setBusy(true);
    setActionErr('');
    try {
      await req('PUT', `/products/${productId}/grouping/groups/${group.id}/members/order`, {
        product_id: members[index].product_id,
        sort_order: target,
      });
      await load();
    } catch (e: any) {
      setActionErr(e.message || 'Помилка зміни порядку');
    } finally {
      setBusy(false);
    }
  };

  const addProduct = async (pid: number) => {
    if (!group) return;
    setBusy(true);
    setActionErr('');
    try {
      await req('POST', `/products/${productId}/grouping/groups/${group.id}/add-product`, {
        product_id: pid,
      });
      setQuery('');
      setResults([]);
      flash('Товар додано до групи.');
      await load();
    } catch (e: any) {
      setActionErr(e.message || 'Помилка додавання товару');
    } finally {
      setBusy(false);
    }
  };

  const removeMember = async (pid: number) => {
    if (!group) return;
    setBusy(true);
    setActionErr('');
    try {
      // Removing from the group only — the product stays in the catalogue.
      await req('DELETE', `/products/${productId}/grouping/groups/${group.id}/remove-product`, {
        product_id: pid,
      });
      flash('Товар вилучено з групи. Товар залишився у каталозі.');
      await load();
    } catch (e: any) {
      setActionErr(e.message || 'Помилка вилучення з групи');
    } finally {
      setBusy(false);
      setConfirm(null);
    }
  };

  const deleteGroup = async () => {
    if (!group) return;
    setBusy(true);
    setActionErr('');
    try {
      // Group deletion removes only the grouping rows — products are not
      // deleted from the catalogue.
      await req('DELETE', `/products/${productId}/grouping/groups/${group.id}`, {});
      flash('Групу видалено. Товари залишилися у каталозі.');
      await load();
    } catch (e: any) {
      setActionErr(e.message || 'Помилка видалення групи');
    } finally {
      setBusy(false);
      setConfirm(null);
    }
  };

  /* ── Render ───────────────────────────────────────────────────────── */

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-6 text-sm text-gray-500">
        <Spinner size="sm" /> Завантаження групи…
      </div>
    );
  }
  if (err) return <ErrorState message={err} onRetry={load} />;

  const searchBox = (
    <div className="space-y-2">
      <div className="flex gap-2">
        <Input
          placeholder="Пошук товарів за назвою або артикулом…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              runSearch();
            }
          }}
        />
        <Button variant="secondary" onClick={runSearch} loading={searching}>
          Знайти
        </Button>
      </div>
      {results.length > 0 && (
        <ul className="divide-y rounded-md border border-gray-200">
          {results.map((r) => (
            <li key={r.id} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
              <span className="min-w-0">
                <span className="block truncate font-medium text-gray-800">{r.name}</span>
                <span className="text-xs text-gray-500">
                  {r.sku ? `Арт.: ${r.sku}` : `#${r.id}`} · {fmtPrice(r.price)}
                </span>
              </span>
              {group ? (
                <Button size="sm" variant="secondary" disabled={busy} onClick={() => addProduct(r.id)}>
                  Додати
                </Button>
              ) : (
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setPicked((p) => [...p, r]);
                    setResults((prev) => prev.filter((x) => x.id !== r.id));
                  }}
                >
                  Обрати
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {query.trim() && !searching && results.length === 0 && (
        <p className="text-xs text-gray-500">Нічого не знайдено.</p>
      )}
    </div>
  );

  return (
    <div className="space-y-5">
      {actionErr && (
        <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {actionErr}
        </div>
      )}
      {okMsg && (
        <div className="rounded-md border border-green-200 bg-green-50 px-3 py-2 text-sm text-green-700">
          {okMsg}
        </div>
      )}

      {!group ? (
        <div className="space-y-4">
          <p className="text-sm text-gray-600">
            Цей товар ще не належить до жодної групи варіантів. Створіть групу, щоб об&apos;єднати
            його з іншими товарами (кольори, розміри тощо). Поточний товар завжди входить до групи.
          </p>
          <label className="block">
            <span className="mb-1 block text-sm font-medium text-gray-700">Назва групи *</span>
            <Input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="Напр.: Колір сорочки" />
          </label>

          <div>
            <span className="mb-1 block text-sm font-medium text-gray-700">Учасники групи</span>
            <ul className="mb-2 flex flex-wrap gap-2">
              <li>
                <Badge tone="blue">Поточний товар (#{productId})</Badge>
              </li>
              {picked.map((p) => (
                <li key={p.id}>
                  <span className="inline-flex items-center gap-1 rounded-full bg-gray-100 px-2 py-0.5 text-xs font-medium text-gray-700">
                    {p.name}
                    <button
                      type="button"
                      aria-label={`Прибрати ${p.name}`}
                      className="text-gray-400 hover:text-red-600"
                      onClick={() => {
                        setPicked((prev) => prev.filter((x) => x.id !== p.id));
                        // If the removed pickup was the chosen main variant,
                        // fall back to the current product to keep the form valid.
                        setNewMainId((cur) => (cur === p.id ? null : cur));
                      }}
                    >
                      ×
                    </button>
                  </span>
                </li>
              ))}
            </ul>
            {searchBox}
          </div>

          {picked.length > 0 && (
            <label className="block">
              <span className="mb-1 block text-sm font-medium text-gray-700">Головний варіант</span>
              <select
                className="w-full rounded-md border border-gray-300 bg-white px-3 py-2 text-sm"
                value={newMainId ?? productId}
                onChange={(e) => setNewMainId(Number(e.target.value))}
              >
                <option value={productId}>Поточний товар (#{productId})</option>
                {picked.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} (#{p.id})
                  </option>
                ))}
              </select>
            </label>
          )}

          <Button onClick={createGroup} loading={busy}>
            Створити групу
          </Button>
        </div>
      ) : (
        <div className="space-y-5">
          <div className="flex flex-wrap items-end gap-3">
            <label className="block min-w-[220px] flex-1">
              <span className="mb-1 block text-sm font-medium text-gray-700">Назва групи</span>
              <Input value={renameValue} onChange={(e) => setRenameValue(e.target.value)} />
            </label>
            <Button
              variant="secondary"
              onClick={renameGroup}
              loading={busy}
              disabled={!renameValue.trim() || renameValue.trim() === group.name}
            >
              Змінити назву
            </Button>
            <Button variant="danger" onClick={() => setConfirm('delete-group')} disabled={busy}>
              Видалити групу
            </Button>
          </div>

          <div>
            <h3 className="mb-2 text-sm font-medium text-gray-700">
              Учасники групи ({members.length})
            </h3>
            {members.length === 0 ? (
              <p className="text-sm text-gray-500">Група порожня — додайте товари нижче.</p>
            ) : (
              <ul className="divide-y rounded-md border border-gray-200">
                {members.map((m, i) => (
                  <li key={m.product_id} className="flex items-center gap-3 px-3 py-2 text-sm">
                    <span className="w-6 text-center text-xs text-gray-400">{i + 1}</span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-medium text-gray-800">
                        {m.name ?? `#${m.product_id}`}
                      </span>
                      <span className="text-xs text-gray-500">
                        {m.sku ? `Арт.: ${m.sku}` : `#${m.product_id}`} · {fmtPrice(m.price)}
                      </span>
                    </span>
                    {m.is_main ? (
                      <Badge tone="green">Головний</Badge>
                    ) : (
                      <Button size="sm" variant="ghost" disabled={busy} onClick={() => setMain(m.product_id)}>
                        Зробити головним
                      </Button>
                    )}
                    <span className="flex items-center gap-1">
                      <button
                        type="button"
                        aria-label="Вище"
                        disabled={busy || i === 0}
                        className="rounded px-2 py-1 text-gray-500 hover:bg-gray-100 disabled:opacity-30"
                        onClick={() => moveMember(i, -1)}
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        aria-label="Нижче"
                        disabled={busy || i === members.length - 1}
                        className="rounded px-2 py-1 text-gray-500 hover:bg-gray-100 disabled:opacity-30"
                        onClick={() => moveMember(i, 1)}
                      >
                        ↓
                      </button>
                      <button
                        type="button"
                        aria-label="Вилучити з групи"
                        disabled={busy}
                        className="rounded px-2 py-1 text-gray-500 hover:bg-red-50 hover:text-red-600 disabled:opacity-30"
                        onClick={() => setConfirm({ remove: m.product_id })}
                      >
                        ✕
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <p className="mt-1 text-xs text-gray-500">
              Вилучення з групи не видаляє товар із каталогу.
            </p>
          </div>

          <div>
            <h3 className="mb-2 text-sm font-medium text-gray-700">Додати товар до групи</h3>
            {searchBox}
          </div>

          <ConfirmDialog
            open={confirm === 'delete-group'}
            title="Видалити групу?"
            message="Групу буде видалено повністю. Товари залишаться у каталозі — видаляться лише зв'язки групування."
            confirmLabel="Видалити групу"
            danger
            busy={busy}
            onConfirm={deleteGroup}
            onCancel={() => setConfirm(null)}
          />
          <ConfirmDialog
            open={typeof confirm === 'object' && confirm !== null}
            title="Вилучити товар із групи?"
            message="Товар буде вилучено лише з цієї групи. Сам товар залишиться у каталозі."
            confirmLabel="Вилучити"
            danger
            busy={busy}
            onConfirm={() => {
              if (typeof confirm === 'object' && confirm !== null) removeMember(confirm.remove);
            }}
            onCancel={() => setConfirm(null)}
          />
        </div>
      )}
    </div>
  );
}



