// Apuração assistida no painel: menu e abas por permissão, confirmação da raiz e textos que nunca escondem bloqueio.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cargaParcial, formatarValorApuracao, motivoBloqueio } from '@ctrl-fiscal/api-client';
import {
  abasVisiveis, confirmacaoRaizOk, motivoNaoConsultar, paValido, podePedirVinculo, podeVerApuracao, tomConciliacao,
} from '../src/components/apuracao/regras.ts';

test('menu só aparece com alguma permissão da apuração', () => {
  assert.equal(podeVerApuracao(['view', 'admin', 'emit']), false);
  assert.equal(podeVerApuracao(null), false);
  assert.equal(podeVerApuracao(['apuracao_view']), true);
  assert.equal(podeVerApuracao(['apuracao_export']), true);
  // apuracao_guia sozinha não abre a tela (guias estão desabilitadas nesta versão)
  assert.equal(podeVerApuracao(['apuracao_guia']), false);
});

test('abas por permissão: exportar só com apuracao_export; dados exigem ver ou configurar', () => {
  assert.deepEqual(abasVisiveis(['apuracao_export']), ['exportar']);
  const ver = abasVisiveis(['apuracao_view']);
  assert.ok(ver.includes('cobertura') && ver.includes('conciliacao') && ver.includes('configuracao'));
  assert.ok(!ver.includes('exportar'));
  assert.ok(abasVisiveis(['apuracao_config', 'apuracao_export']).includes('exportar'));
  assert.deepEqual(abasVisiveis(['view']), []);
});

test('pedir vínculo exige admin E apuracao_config', () => {
  assert.equal(podePedirVinculo(['apuracao_config']), false);
  assert.equal(podePedirVinculo(['admin']), false);
  assert.equal(podePedirVinculo(['admin', 'apuracao_config']), true);
});

test('confirmação da raiz: exata, 8 caracteres, aceita pontuação e minúsculas (CNPJ alfanumérico)', () => {
  assert.equal(confirmacaoRaizOk('33.444.555', '33444555'), true);
  assert.equal(confirmacaoRaizOk('3344455', '33444555'), false);
  assert.equal(confirmacaoRaizOk('33444556', '33444555'), false);
  assert.equal(confirmacaoRaizOk('ab.cde.fgh', 'ABCDEFGH'), true);
});

test('consulta: sem permissão, com bloqueio ou sem cota mostra o motivo no lugar do botão', () => {
  const pronto = { bloqueios: [], pronto_para_consultar: true };
  assert.match(motivoNaoConsultar(pronto, ['apuracao_view'], 4)!, /Configurar apuração/);
  assert.equal(motivoNaoConsultar(pronto, ['apuracao_config'], 4), null);
  assert.match(motivoNaoConsultar(pronto, ['apuracao_config'], 0)!, /4 consultas de hoje/);
  const bloqueado = { bloqueios: [{ code: 'CONTRATO_NAO_CONFIRMADO', message: 'Contrato real não confirmado.', escopo: 'conector' }], pronto_para_consultar: false };
  assert.equal(motivoNaoConsultar(bloqueado, ['apuracao_config'], 4), 'Contrato real não confirmado.');
  assert.match(motivoNaoConsultar(undefined, ['apuracao_config'], 4)!, /indisponível/);
});

test('valores: não carregado é traço, nunca zero; carga parcial sem estado é parcial', () => {
  assert.equal(formatarValorApuracao(null), '—');
  assert.equal(formatarValorApuracao(undefined), '—');
  assert.equal(formatarValorApuracao('0.00'), '0,00');
  assert.equal(formatarValorApuracao('1234.5'), '1.234,50');
  assert.equal(cargaParcial(null), true);
  const apis = (p: boolean) => ({ cobertura: { apis: { debitos: { carga_parcial: p }, creditos: { carga_parcial: false } } } }) as never;
  assert.equal(cargaParcial(apis(true)), true);
  assert.equal(cargaParcial(apis(false)), false);
  assert.equal(motivoBloqueio({ bloqueios: [] }), null);
});

test('situações da conciliação e período', () => {
  assert.equal(tomConciliacao('CASADO'), 'AUTHORIZED');
  assert.equal(tomConciliacao('DIVERGENTE'), 'REJECTED');
  assert.equal(tomConciliacao('AGUARDANDO_CARGA'), 'PROCESSING');
  assert.equal(paValido('2027-01'), true);
  assert.equal(paValido('2027-13'), false);
});
