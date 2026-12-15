// Corpo enviado ao servidor ao criar/editar rascunho: o perfil de serviço escolhido (e seu desvínculo) e os campos do
// serviço sem normalização no cliente (cCIB, inscrição imobiliária, infoCompl) não podem ser descartados no caminho.
import test from 'node:test';
import assert from 'node:assert/strict';
import { HttpFiscalApiClient, MockFiscalApiClient, ProblemDetailsException } from '../src/index.ts';

async function corpoEnviado(acao: (api: HttpFiscalApiClient) => Promise<unknown>): Promise<{ url: string; method: string; body: any }> {
  const original = globalThis.fetch;
  let capturado: { url: string; method: string; body: any } | null = null;
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    capturado = { url: String(url), method: String(init.method), body: JSON.parse(String(init.body)) };
    return new Response(JSON.stringify({ id: 'd1', version: 2 }), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }) as typeof fetch;
  try {
    await acao(new HttpFiscalApiClient('/api/fiscal/v1'));
  } finally {
    globalThis.fetch = original;
  }
  assert.ok(capturado, 'nenhuma requisição enviada');
  return capturado!;
}

const servico = { national_code: '010101', nbs_code: '115021000', description: 'Desenvolvimento fictício' };

test('PATCH leva a troca do perfil de serviço (antes era descartada e o servidor mantinha o perfil anterior)', async () => {
  const r = await corpoEnviado((api) => api.updateDraft('emp', 'd1', {
    expected_version: 3, customer_id: 'cli', service_profile_id: 'perfil-p2', service: servico }));
  assert.equal(r.method, 'PATCH');
  assert.ok(r.url.endsWith('/companies/emp/drafts/d1'));
  assert.equal(r.body.service_profile_id, 'perfil-p2');
  assert.equal(r.body.customer_id, 'cli');
});

test('PATCH com null desvincula o perfil; sem o campo, o vínculo não é tocado', async () => {
  const des = await corpoEnviado((api) => api.updateDraft('emp', 'd1', { expected_version: 3, service_profile_id: null }));
  assert.ok('service_profile_id' in des.body);
  assert.equal(des.body.service_profile_id, null);
  const sem = await corpoEnviado((api) => api.updateDraft('emp', 'd1', { expected_version: 3, amount: '10.00' }));
  assert.ok(!('service_profile_id' in sem.body));
});

test('criação leva o perfil escolhido e os campos do serviço sem normalização local', async () => {
  const info = { order_number: 'PED-FICT-1', notes: 'Observação fictícia' };
  const r = await corpoEnviado((api) => api.createDraft('emp', {
    customer_id: 'cli', competence: '2026-12', amount: '10.00', service_profile_id: 'perfil-p1',
    service: { ...servico, obra_cib: 'AB12CD34', obra_property_registration: ' 123 ', additional_info: info },
  } as any));
  assert.equal(r.method, 'POST');
  assert.equal(r.body.service_profile_id, 'perfil-p1');
  assert.equal(r.body.service.obra_cib, 'AB12CD34');
  assert.equal(r.body.service.obra_property_registration, '123');
  assert.deepEqual(r.body.service.additional_info, info);
});

test('PATCH leva cCIB, inscrição imobiliária e infoCompl (null remove)', async () => {
  const r = await corpoEnviado((api) => api.updateDraft('emp', 'd1', { expected_version: 3,
    service: { ...servico, obra_cib: null, obra_property_registration: null, additional_info: null } }));
  assert.equal(r.body.service.obra_cib, null);
  assert.equal(r.body.service.obra_property_registration, null);
  assert.equal(r.body.service.additional_info, null);
});

test('demonstração: troca persiste e rascunho fora da edição é recusado como no servidor', async () => {
  const api = new MockFiscalApiClient();
  const emp = 'cmp-alpha-1111-uuid';
  const lista = (await api.getDrafts(emp)).items;
  const editavel = lista.find((d) => d.status === 'DRAFT')!;
  const salvo = await api.updateDraft(emp, editavel.id, { expected_version: editavel.version, service_profile_id: 'perfil-x' });
  assert.equal(salvo.service_profile_id, 'perfil-x');
  const agendado = lista.find((d) => d.status === 'SCHEDULED');
  if (agendado) {
    await assert.rejects(api.updateDraft(emp, agendado.id, { expected_version: agendado.version, service_profile_id: 'perfil-x' }),
      (e: unknown) => e instanceof ProblemDetailsException && e.problem.code === 'DRAFT_LOCKED');
  }
});
