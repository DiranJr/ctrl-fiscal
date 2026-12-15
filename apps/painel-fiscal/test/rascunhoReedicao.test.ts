// Reedição do rascunho: cCIB, inscrição imobiliária e infoCompl carregados do servidor no editor voltam iguais em cada
// PATCH seguinte (mesmos conversores de Nova NFS-e e do editor de Rascunhos, e o cliente HTTP real). Dados fictícios.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { HttpFiscalApiClient, type DraftService } from '@ctrl-fiscal/api-client';
import { obraFromService, obraToService } from '../src/components/ObraFields.tsx';
import { infoComplFromService, infoComplToPayload } from '../src/components/InfoComplFields.tsx';

const SALVO = {
  description: 'Obra fictícia', national_code: '070201', municipal_code: null, nbs_code: '114052200',
  location_code: null, obra_code: null, obra_address: null, obra_cib: 'AB12345X',
  obra_property_registration: 'IPTU-FICT-77',
  additional_info: { technical_doc: 'ART FICT 1234', document_reference: 'Contrato fictício 15/2026',
    order_number: 'PED-FICT-77', order_items: ['1', '2'], notes: 'Observação fictícia' },
} as unknown as DraftService;

/** Corpo do PATCH que o cliente HTTP envia; a resposta simulada devolve o serviço como o servidor gravaria. */
async function salvar(service: DraftService, extra: Record<string, unknown> = {}): Promise<any> {
  const original = globalThis.fetch;
  let corpo: any = null;
  globalThis.fetch = (async (_url: string, init: RequestInit) => {
    corpo = JSON.parse(String(init.body));
    return new Response(JSON.stringify({ id: 'd1', version: 5, service: { ...SALVO, ...corpo.service } }),
      { status: 200, headers: { 'Content-Type': 'application/json' } });
  }) as typeof fetch;
  try {
    await new HttpFiscalApiClient('/api/fiscal/v1').updateDraft('emp', 'd1', { expected_version: 4, service, ...extra });
  } finally {
    globalThis.fetch = original;
  }
  return corpo;
}

/** Como os editores montam o serviço do PATCH a partir do que carregaram (sem o usuário mexer nesses campos). */
const servicoDoEditor = (s: DraftService, descricao = s.description): DraftService => ({
  description: descricao, national_code: s.national_code, nbs_code: s.nbs_code,
  ...obraToService(obraFromService(s), true),
  additional_info: infoComplToPayload(infoComplFromService(s)),
} as DraftService);

const tres = (s: any) => ({ obra_cib: s.obra_cib, obra_property_registration: s.obra_property_registration,
  additional_info: s.additional_info });

test('reabrir e salvar de novo: cCIB, inscrição imobiliária e infoCompl voltam iguais no PATCH', async () => {
  const corpo = await salvar(servicoDoEditor(SALVO));
  assert.deepEqual(tres(corpo.service), tres(SALVO));
  assert.equal(corpo.service.obra_code, null); // escolha do XSD: só o cCIB identifica a obra
  assert.equal(corpo.service.obra_address, null);
});

test('segunda e terceira reedições (reabrindo o que foi salvo) continuam iguais', async () => {
  let atual: any = SALVO;
  for (const descricao of ['Obra fictícia revisada', 'Obra fictícia revisada de novo']) {
    const corpo = await salvar(servicoDoEditor(atual, descricao));
    assert.deepEqual(tres(corpo.service), tres(SALVO));
    assert.equal(corpo.service.description, descricao);
    atual = { ...SALVO, ...corpo.service };
  }
});

test('reedição com troca de perfil leva o perfil novo e mantém os três campos', async () => {
  const corpo = await salvar(servicoDoEditor(SALVO), { service_profile_id: 'perfil-ficticio-p1' });
  assert.equal(corpo.service_profile_id, 'perfil-ficticio-p1');
  assert.deepEqual(tres(corpo.service), tres(SALVO));
});

test('infoCompl esvaziado no editor vai como null (remoção explícita); a obra fica', async () => {
  const s = { ...servicoDoEditor(SALVO), additional_info: infoComplToPayload(infoComplFromService(null)) } as DraftService;
  const corpo = await salvar(s);
  assert.ok('additional_info' in corpo.service);
  assert.equal(corpo.service.additional_info, null);
  assert.equal(corpo.service.obra_cib, 'AB12345X');
});
