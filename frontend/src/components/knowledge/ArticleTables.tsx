import { useState } from "react";
import { ErrorMessage } from "@/components/curation/Common";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableFooter, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useCuration } from "@/lib/curation";

type SourceCell = {
  row: number; column: number; colspan: number; rowspan: number;
  tag: "td" | "th"; locator: string; text: string; footnote_refs: string[];
  inline?: { style: "text" | "sup" | "sub"; value: string }[];
};
type SourceTable = {
  number: number; source_id: string | null; label: string; caption: string; locator: string;
  rows: { number: number; group: "thead" | "tbody" | "tfoot"; cells: SourceCell[] }[];
  columns: number; unavailable?: string; footnotes: { id: string | null; text: string }[];
};

function Contents({ cell }: { cell: SourceCell }) {
  return cell.inline ? cell.inline.map((part, i) => {
    if (part.style === "sup") return <sup key={i}>{part.value}</sup>;
    if (part.style === "sub") return <sub key={i}>{part.value}</sub>;
    return part.value;
  }) : cell.text;
}

function CellContext({ table, cell }: { table: SourceTable; cell: SourceCell }) {
  const columnHeaders = table.rows.filter(row => row.group === "thead" && row.number < cell.row)
    .flatMap(row => row.cells.filter(header => header.column <= cell.column && cell.column < header.column + header.colspan));
  const firstColumn = table.rows.flatMap(row => row.cells.filter(c =>
    c.column === 1 && c.row <= cell.row && cell.row < c.row + c.rowspan));
  const refs = new Set([...columnHeaders, ...firstColumn, cell].flatMap(c => c.footnote_refs));
  return <div className="grid gap-1 rounded-md border p-3 text-sm" aria-live="polite">
    <p>第 {cell.row} 行 · 第 {cell.column} 列<strong className="ml-3"><Contents cell={cell} /></strong></p>
    {firstColumn[0]?.text && <p>首列　<Contents cell={firstColumn[0]} /></p>}
    {columnHeaders.some(c => c.text) && <p>表顶列标题　{columnHeaders.map(c => c.text).filter(Boolean).join(" / ")}</p>}
    {cell.tag === "td" && <p className="text-xs text-muted-foreground">分组标题和单位也可能列在表体内，请对照上方原表。</p>}
    {table.footnotes.filter(note => note.id && refs.has(note.id)).map((note, i) => <p key={i}>关联脚注　{note.text}</p>)}
    <code className="break-all text-xs text-muted-foreground">{cell.locator}</code>
  </div>;
}

function Grid({ table, selected, select }: { table: SourceTable; selected: SourceCell | null; select: (c: SourceCell) => void }) {
  const groups: SourceTable["rows"][] = [];
  for (const row of table.rows) {
    const last = groups.at(-1);
    if (!last || last[0].group !== row.group) groups.push([row]);
    else last.push(row);
  }
  return <Table aria-label={table.label || `表 ${table.number}`}>
    {groups.map(group => {
      const Section = { thead: TableHeader, tbody: TableBody, tfoot: TableFooter }[group[0].group];
      return <Section key={group[0].number}>{group.map(row => <TableRow key={row.number}>
        {row.cells.map(cell => {
          const Component = cell.tag === "th" ? TableHead : TableCell;
          return <Component key={cell.locator} colSpan={cell.colspan} rowSpan={cell.rowspan}>
            {cell.text ? <button type="button" aria-pressed={selected?.locator === cell.locator}
              className="max-w-72 cursor-pointer rounded-sm text-left whitespace-normal underline-offset-2 hover:underline aria-pressed:bg-accent focus-visible:outline"
              title={`第 ${cell.row} 行，第 ${cell.column} 列`} onClick={() => select(cell)}>
              <Contents cell={cell} />
            </button> : null}
          </Component>;
        })}
      </TableRow>)}</Section>;
    })}
  </Table>;
}

function PaperTable({ table }: { table: SourceTable }) {
  const [opened, setOpened] = useState(false);
  const [selected, setSelected] = useState<SourceCell | null>(null);
  return <details className="min-w-0 rounded-md border p-3" onToggle={e => setOpened(e.currentTarget.open)}>
    <summary className="cursor-pointer break-words font-medium">{table.label || `表 ${table.number}`}　{table.caption}</summary>
    {opened && <div className="mt-3 flex min-w-0 flex-col gap-3">
      <p className="break-all text-xs text-muted-foreground">{table.source_id || table.locator}</p>
      {table.unavailable ? <p>{table.unavailable}</p> : <>
        <p className="text-sm text-muted-foreground">选择单元格可核对原文行列和出处。</p>
        <Grid table={table} selected={selected} select={setSelected} />
        {selected && <CellContext table={table} cell={selected} />}
      </>}
      {table.footnotes.length > 0 && <div className="grid gap-1 text-sm">
        <p className="font-medium">表下注</p>{table.footnotes.map((note, i) => <p key={i}>{note.text}</p>)}
      </div>}
    </div>}
  </details>;
}

export function ArticleTables({ versionId }: { versionId: string }) {
  const [open, setOpen] = useState(false);
  const tables = useCuration<{ tables: SourceTable[] }>(open ? `knowledge/versions/${versionId}/tables/` : null);
  return <details className="min-w-0 rounded-md border p-3" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">原文结果表</summary>
    {open && <div className="mt-3 grid min-w-0 grid-cols-1 gap-3">
      <ErrorMessage error={tables.error} />
      {tables.error && <Button type="button" variant="outline" size="sm" className="justify-self-start" onClick={tables.refresh}>重试</Button>}
      {tables.loading && <p>正在读取原文表格…</p>}
      {tables.data?.tables.length === 0 && <p>这个版本没有 JATS 表格。</p>}
      {tables.data?.tables.map(table => <PaperTable key={table.locator} table={table} />)}
    </div>}
  </details>;
}
