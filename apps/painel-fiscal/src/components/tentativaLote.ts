// Tentativa de criação de lote ("Emitir agora" / "Agendar"): chave de idempotência curta e estável.
//
// A chave identifica a TENTATIVA, não o conteúdo: é gerada uma vez (batch-<uuid>, 42 caracteres, dentro do
// limite de 128 do servidor) e reaproveitada enquanto o pedido for exatamente o mesmo — empresa, ambiente,
// modo, horário, fuso, rascunhos, versões e confirmação de produção. Clique repetido, nova tentativa após
// timeout ou erro de rede reenviam a MESMA chave, e o servidor devolve o mesmo lote (ou executa uma única vez).
// Qualquer mudança no pedido abre outra tentativa com outra chave; o servidor continua conferindo a versão de
// cada rascunho, então uma tentativa nova nunca reaproveita rascunhos que já entraram em lote.

export const LIMITE_CHAVE = 128;

export type EstadoTentativa = 'NOVA' | 'INCERTA' | 'RECUSADA' | 'CONCLUIDA';

export interface PedidoLote {
  companyId: string;
  environment: string;
  /** Corpo exato enviado ao servidor. */
  corpo: unknown;
}

export interface TentativaLote {
  assinatura: string;
  chave: string;
  estado: EstadoTentativa;
  /** A tentativa anterior (outro pedido) terminou sem resposta conclusiva. */
  substituiIncerta?: boolean;
}

/** JSON com chaves ordenadas: o mesmo pedido gera sempre a mesma assinatura. */
export function canonico(valor: unknown): string {
  if (valor === undefined) return 'null';
  if (valor === null || typeof valor !== 'object') return JSON.stringify(valor);
  if (Array.isArray(valor)) return `[${valor.map(canonico).join(',')}]`;
  const obj = valor as Record<string, unknown>;
  return `{${Object.keys(obj).filter((k) => obj[k] !== undefined).sort()
    .map((k) => `${JSON.stringify(k)}:${canonico(obj[k])}`).join(',')}}`;
}

export function assinaturaPedido(p: PedidoLote): string {
  return canonico({ empresa: p.companyId, ambiente: p.environment, corpo: p.corpo });
}

export function gerarChave(): string {
  return `batch-${globalThis.crypto.randomUUID()}`;
}

/** Reaproveita a tentativa se o pedido for o mesmo; senão abre outra, com chave nova. */
export function tentativaPara(
  anterior: TentativaLote | null,
  pedido: PedidoLote,
  novaChave: () => string = gerarChave,
): TentativaLote {
  const assinatura = assinaturaPedido(pedido);
  if (anterior && anterior.assinatura === assinatura) return anterior;
  const chave = novaChave();
  if (!chave || chave.length > LIMITE_CHAVE || !/^[A-Za-z0-9_:.-]+$/.test(chave)) {
    throw new Error('Chave de idempotência inválida.');
  }
  return { assinatura, chave, estado: 'NOVA', substituiIncerta: anterior?.estado === 'INCERTA' };
}

/**
 * RECUSADA: o servidor respondeu e recusou (4xx) — nada foi criado.
 * INCERTA: sem resposta conclusiva (rede, timeout, 408/429, 5xx) — o lote pode ter sido criado; repetir com a
 * mesma chave é seguro e devolve o mesmo resultado.
 */
export function classificarFalha(err: unknown): Exclude<EstadoTentativa, 'NOVA' | 'CONCLUIDA'> {
  const status = (err as { problem?: { status?: unknown } } | null)?.problem?.status;
  if (typeof status === 'number' && status >= 400 && status < 500 && status !== 408 && status !== 429) {
    return 'RECUSADA';
  }
  return 'INCERTA';
}

export function comEstado(t: TentativaLote, estado: EstadoTentativa): TentativaLote {
  return { ...t, estado };
}

export const MENSAGEM_INCERTA =
  'Não foi possível confirmar se o lote foi criado. Confirme de novo: a mesma tentativa será reenviada e, se o '
  + 'lote já existir, ele será devolvido sem criar outro.';

export const AVISO_SUBSTITUI_INCERTA =
  'A tentativa anterior ficou sem confirmação. Confira em Agendamentos antes de enviar um pedido diferente.';
