// Chave de idempotência do lote (Emitir agora / Agendar): curta, estável na mesma tentativa, nova quando o pedido muda.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  LIMITE_CHAVE, assinaturaPedido, canonico, classificarFalha, comEstado, gerarChave, tentativaPara,
  type PedidoLote,
} from '../src/components/tentativaLote.ts';

const EMPRESA = '7f3c2a10-0000-4000-8000-00000000000a';
const uuid = (i: number) => `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`;

function pedido(n: number, extra: Partial<{ companyId: string; environment: string; mode: string; versao: number;
  scheduled_at: string; timezone: string; confirmacao: unknown; ids: string[] }> = {}): PedidoLote {
  const ids = extra.ids ?? Array.from({ length: n }, (_, i) => uuid(i + 1));
  return {
    companyId: extra.companyId ?? EMPRESA,
    environment: extra.environment ?? 'production',
    corpo: {
      drafts: ids.map((id) => ({ id, expected_version: extra.versao ?? 3 })),
      mode: extra.mode ?? 'SCHEDULED',
      ...(extra.scheduled_at !== undefined ? { scheduled_at: extra.scheduled_at } : { scheduled_at: '2026-12-10T03:05:00Z' }),
      timezone: extra.timezone ?? 'America/Sao_Paulo',
      ...(extra.confirmacao !== undefined ? { production_confirmation: extra.confirmacao } : {}),
    },
  };
}

function chaveValida(chave: string) {
  assert.ok(chave.length <= LIMITE_CHAVE, `chave com ${chave.length} caracteres`);
  assert.match(chave, /^[A-Za-z0-9_:.-]+$/);
}

test('esquema antigo estourava o limite do servidor já com 2 rascunhos (regressão documentada)', () => {
  const antiga = (n: number) => `batch-${EMPRESA}-SCHEDULED-${Array.from({ length: n }, (_, i) => `${uuid(i + 1)}.3`).join('_')}`
    .slice(0, 200);
  assert.ok(antiga(1).length <= LIMITE_CHAVE);
  assert.ok(antiga(2).length > LIMITE_CHAVE); // 422 IDEMPOTENCY_KEY_REQUIRED no servidor
});

for (const n of [1, 2, 3, 50, 500]) {
  test(`${n} rascunho(s): chave curta, válida e reaproveitada no mesmo pedido`, () => {
    const t = tentativaPara(null, pedido(n));
    chaveValida(t.chave);
    assert.equal(t.chave.length, 42); // batch-<uuid>
    assert.equal(t.estado, 'NOVA');
    // duplo clique / repetição: mesmo pedido montado de novo => mesma tentativa e mesma chave
    assert.equal(tentativaPara(t, pedido(n)).chave, t.chave);
  });
}

test('timeout, erro de rede e 5xx: tentativa incerta reaproveita a MESMA chave, sem lote novo', () => {
  const t = tentativaPara(null, pedido(2));
  for (const falha of [new TypeError('Failed to fetch'), new DOMException('timeout', 'AbortError'),
    { problem: { status: 504 } }, { problem: { status: 503 } }, { problem: { status: 500 } },
    { problem: { status: 408 } }, { problem: { status: 429 } }]) {
    const incerta = comEstado(t, classificarFalha(falha));
    assert.equal(incerta.estado, 'INCERTA');
    const repetida = tentativaPara(incerta, pedido(2));
    assert.equal(repetida.chave, t.chave);
    assert.notEqual(repetida.substituiIncerta, true);
  }
});

test('recusa do servidor (4xx) é conclusiva; a mesma requisição repetida mantém a chave', () => {
  for (const status of [400, 401, 403, 404, 409, 422]) {
    assert.equal(classificarFalha({ problem: { status } }), 'RECUSADA');
  }
  const t = comEstado(tentativaPara(null, pedido(3)), 'RECUSADA');
  assert.equal(tentativaPara(t, pedido(3)).chave, t.chave);
});

test('pedido concluído repetido devolve a mesma chave (o servidor devolve o mesmo lote)', () => {
  const t = comEstado(tentativaPara(null, pedido(5)), 'CONCLUIDA');
  assert.equal(tentativaPara(t, pedido(5)).chave, t.chave);
});

test('mudar empresa, ambiente, seleção, versões, modo, horário, fuso ou confirmação invalida a tentativa', () => {
  const base = tentativaPara(null, pedido(3));
  const variacoes: PedidoLote[] = [
    pedido(3, { companyId: '7f3c2a10-0000-4000-8000-00000000000b' }),
    pedido(3, { environment: 'restricted' }),
    pedido(2),
    pedido(4),
    pedido(3, { ids: [uuid(1), uuid(2), uuid(9)] }),
    pedido(3, { versao: 4 }),
    pedido(3, { mode: 'NOW', scheduled_at: undefined as unknown as string }),
    pedido(3, { scheduled_at: '2026-12-10T03:06:00Z' }),
    pedido(3, { timezone: 'America/Manaus' }),
    pedido(3, { confirmacao: { total: '10.00' } }),
  ];
  const chaves = new Set([base.chave]);
  for (const v of variacoes) {
    assert.notEqual(assinaturaPedido(v), base.assinatura);
    const nova = tentativaPara(base, v);
    assert.notEqual(nova.chave, base.chave);
    assert.equal(nova.estado, 'NOVA');
    chaveValida(nova.chave);
    chaves.add(nova.chave);
  }
  assert.equal(chaves.size, variacoes.length + 1);
});

test('pedido diferente depois de resultado incerto é sinalizado para conferência antes de enviar', () => {
  const incerta = comEstado(tentativaPara(null, pedido(2)), 'INCERTA');
  const outra = tentativaPara(incerta, pedido(3));
  assert.equal(outra.substituiIncerta, true);
  // depois que a pessoa vê o aviso, o mesmo pedido segue com a chave nova (sem novo aviso)
  const conferida = { ...outra, substituiIncerta: false };
  assert.equal(tentativaPara(conferida, pedido(3)).chave, outra.chave);
  // tentativa anterior conclusiva não pede conferência extra
  assert.notEqual(tentativaPara(comEstado(incerta, 'RECUSADA'), pedido(3)).substituiIncerta, true);
});

test('assinatura não depende da ordem das chaves do objeto', () => {
  assert.equal(canonico({ b: 1, a: { d: 2, c: [1, { f: 1, e: 2 }] } }), canonico({ a: { c: [1, { e: 2, f: 1 }], d: 2 }, b: 1 }));
  assert.equal(canonico({ a: 1, b: undefined }), canonico({ a: 1 }));
});

test('chaves geradas são distintas e recusamos gerador inválido', () => {
  const s = new Set(Array.from({ length: 200 }, () => gerarChave()));
  assert.equal(s.size, 200);
  assert.throws(() => tentativaPara(null, pedido(1), () => 'x'.repeat(129)));
  assert.throws(() => tentativaPara(null, pedido(1), () => 'chave com espaço'));
});
