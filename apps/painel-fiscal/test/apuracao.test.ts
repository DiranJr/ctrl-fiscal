// Apuração assistida no painel: menu e abas por permissão, confirmação da raiz e textos que nunca escondem bloqueio.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cargaParcial, formatarValorApuracao, motivoBloqueio } from '@ctrl-fiscal/api-client';
import {
  abasVisiveis, confirmacaoRaizOk, etapasConexao, motivoAcaoBloqueada, motivoNaoConsultar, paValido, podeAdministrarCredencial, podePedirVinculo,
  podeVerApuracao, tomConciliacao,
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

test('aba Pagamentos CBS aparece para quem vê a apuração', () => {
  assert.ok(abasVisiveis(['apuracao_view']).includes('pagamentos'));
  assert.ok(!abasVisiveis(['apuracao_export']).includes('pagamentos'));
});

test('administrar a credencial CBS exige admin E apuracao_config', () => {
  assert.equal(podeAdministrarCredencial(['apuracao_config']), false);
  assert.equal(podeAdministrarCredencial(['admin', 'apuracao_view']), false);
  assert.equal(podeAdministrarCredencial(['admin', 'apuracao_config']), true);
  assert.equal(podeAdministrarCredencial(null), false);
});

const cred = (extra: Record<string, unknown> = {}) => ({
  presente: true, impressao: 'abcd1234', kid: 'k1', atualizada_em: '2026-12-04T10:00:00Z',
  validade: { validade: null, situacao: 'NAO_INFORMADA' as const, dias: null }, validacao: null, ...extra,
});
const semConsulta = {
  consulta: { situacao: 'SEM_CONSULTA' as const, em: null, api: null, codigo: null, mensagem: null },
  sincronizacao: { situacao: 'SEM_SINCRONIZACAO' as const, em: null, api: null },
};
const estados = (e: ReturnType<typeof etapasConexao>) => e.map((x) => x.estado).join(',');

test('cinco estados: nada configurado', () => {
  const e = etapasConexao({ habilitado: false, credencial: { presente: false, impressao: null, kid: null, atualizada_em: null } }, null);
  assert.deepEqual(e.map((x) => x.etapa), ['modulo', 'credencial', 'autenticacao', 'consulta', 'sincronizacao']);
  assert.equal(estados(e), 'PENDENTE,PENDENTE,PENDENTE,PENDENTE,PENDENTE');
});

test('credencial preenchida NÃO é autenticação validada', () => {
  const e = etapasConexao({ habilitado: true, credencial: cred() }, semConsulta);
  assert.equal(estados(e), 'OK,OK,PENDENTE,PENDENTE,PENDENTE');
  assert.match(e[2].texto, /Testar conexão/);
});

test('autenticação validada NÃO é consulta autorizada nem sincronização', () => {
  const e = etapasConexao({ habilitado: true, credencial: cred({ validacao: { resultado: 'VALIDADA', em: '2026-12-04T10:05:00Z', codigo: null, mensagem: null } }) }, semConsulta);
  assert.equal(estados(e), 'OK,OK,OK,PENDENTE,PENDENTE');
  assert.match(e[3].texto, /autenticar não basta/);
});

test('autenticação recusada e validade vencida aparecem como falha', () => {
  const e = etapasConexao({ habilitado: true, credencial: cred({
    validade: { validade: '2026-11-01', situacao: 'VENCIDA', dias: -33 },
    validacao: { resultado: 'RECUSADA', em: '2026-12-04T10:05:00Z', codigo: 'http_401', mensagem: 'Recusada [HTTP 401]' },
  }) }, semConsulta);
  assert.equal(estados(e), 'OK,FALHA,FALHA,PENDENTE,PENDENTE');
  assert.equal(e[2].texto, 'Recusada [HTTP 401]');
});

test('consulta autorizada e sincronização concluída só pelo que o órgão respondeu', () => {
  const e = etapasConexao({ habilitado: true, credencial: cred({ validacao: { resultado: 'VALIDADA', em: 'x', codigo: null, mensagem: null } }) }, {
    consulta: { situacao: 'AUTORIZADA', em: 'x', api: 'debitos', codigo: null, mensagem: null },
    sincronizacao: { situacao: 'CONCLUIDA', em: 'x', api: 'debitos' },
  });
  assert.equal(estados(e), 'OK,OK,OK,OK,OK');
  const r = etapasConexao({ habilitado: true, credencial: cred() }, {
    consulta: { situacao: 'RECUSADA', em: 'x', api: 'debitos', codigo: 'ERRO', mensagem: '[HTTP 403] sem escopo' },
    sincronizacao: { situacao: 'SEM_SINCRONIZACAO', em: null, api: null },
  });
  assert.equal(r[3].estado, 'FALHA');
});

test('sem credencial, estados 3 a 5 não herdam resultado antigo', () => {
  const e = etapasConexao({ habilitado: true, credencial: { presente: false, impressao: null, kid: null, atualizada_em: null,
    validacao: { resultado: 'VALIDADA', em: 'x', codigo: null, mensagem: null } } }, {
    consulta: { situacao: 'AUTORIZADA', em: 'x', api: 'debitos', codigo: null, mensagem: null },
    sincronizacao: { situacao: 'CONCLUIDA', em: 'x', api: 'debitos' },
  });
  assert.equal(estados(e), 'OK,PENDENTE,PENDENTE,PENDENTE,PENDENTE');
});

const bl = (code: string, escopo: string, message = `motivo ${code}`) => ({ code, escopo, message });

test('motivo por ação: cadastrar só depende do conector e do cofre; testar também do contrato', () => {
  const producao = { bloqueios: [bl('CREDENCIAL_AUSENTE', 'workspace'), bl('CONTRATO_NAO_CONFIRMADO', 'orgao', 'Formato do /token não publicado.')] };
  assert.equal(motivoAcaoBloqueada(producao, 'cadastrar'), null); // salvar só cifra: liberado
  assert.equal(motivoAcaoBloqueada(producao, 'testar'), 'Formato do /token não publicado.');
  const semCofre = { bloqueios: [bl('COFRE_INDISPONIVEL', 'instalacao', 'Cofre sem chave.')] };
  assert.equal(motivoAcaoBloqueada(semCofre, 'cadastrar'), 'Cofre sem chave.');
  assert.equal(motivoAcaoBloqueada({ bloqueios: [bl('CONECTOR_NAO_CONFIGURADO', 'instalacao', 'Sem conector.')] }, 'cadastrar'), 'Sem conector.');
  // bloqueios do workspace (módulo, vínculo, terceiros) não impedem cadastrar nem testar
  assert.equal(motivoAcaoBloqueada({ bloqueios: [bl('MODULO_DESABILITADO', 'workspace'), bl('VINCULO_RAIZ_AUSENTE', 'workspace')] }, 'testar'), null);
  // mensagens repetidas (vários motivos do mesmo contrato) aparecem uma vez
  assert.equal(motivoAcaoBloqueada({ bloqueios: [bl('A', 'orgao', 'x.'), bl('B', 'orgao', 'x.')] }, 'testar'), 'x.');
  assert.equal(motivoAcaoBloqueada(null, 'testar'), null);
});

test('conexão real desativada no workspace impede testar (fala com a Receita), não impede cadastrar', () => {
  const m = { bloqueios: [bl('CONEXAO_REAL_DESATIVADA', 'workspace', 'Conexão real desativada.'), bl('VINCULO_RAIZ_AUSENTE', 'workspace')] };
  assert.equal(motivoAcaoBloqueada(m, 'cadastrar'), null);
  assert.equal(motivoAcaoBloqueada(m, 'testar'), 'Conexão real desativada.');
  const e = etapasConexao({ habilitado: true, credencial: cred(), bloqueios: m.bloqueios }, semConsulta);
  assert.equal(estados(e), 'OK,OK,BLOQUEADA,BLOQUEADA,PENDENTE');
  assert.match(e[2].texto, /Teste indisponível agora: Conexão real desativada\./);
});

test('autenticação e consulta bloqueadas mostram o motivo; o cadastro continua "Sim"', () => {
  const e = etapasConexao({ habilitado: true, credencial: cred(),
    bloqueios: [bl('CONTRATO_NAO_CONFIRMADO', 'orgao', 'Formato do /token não publicado.')] }, semConsulta);
  assert.equal(estados(e), 'OK,OK,BLOQUEADA,BLOQUEADA,PENDENTE');
  assert.match(e[2].texto, /Teste indisponível agora: Formato do \/token não publicado\./);
  assert.match(e[3].texto, /Consulta indisponível agora/);
  // sem credencial nada fica "bloqueado": continua pendente (depende da credencial)
  const vazio = etapasConexao({ habilitado: true, credencial: { presente: false, impressao: null, kid: null, atualizada_em: null },
    bloqueios: [bl('CONTRATO_NAO_CONFIRMADO', 'orgao')] }, null);
  assert.equal(estados(vazio), 'OK,PENDENTE,PENDENTE,PENDENTE,PENDENTE');
  // resultado já obtido do órgão prevalece sobre o bloqueio atual
  const validada = etapasConexao({ habilitado: true, credencial: cred({ validacao: { resultado: 'VALIDADA', em: 'x', codigo: null, mensagem: null } }),
    bloqueios: [bl('CONECTOR_INDISPONIVEL', 'instalacao')] }, semConsulta);
  assert.equal(estados(validada), 'OK,OK,OK,BLOQUEADA,PENDENTE');
});
