import React, { useState } from 'react';
import { Badge, Button, Input, Modal, Select } from '@ctrl-fiscal/ui';
import { ConfigApuracao, ModuloApuracao, TerceirosConsomem, VinculoRaiz } from '@ctrl-fiscal/api-client';
import { ScreenSection } from '../screen/ScreenSection.js';
import { Notice } from '../screen/Notice.js';
import { AbaProps, dataHora, LinhaRotulo, mensagemErro, Mono } from './comum.js';
import { confirmacaoRaizOk, podeConfigurar, podePedirVinculo } from './regras.js';

const NOME_VINCULO: Record<VinculoRaiz['status'], string> = {
  PENDENTE: 'Pedido pendente (aguarda o SUPER_ADMIN)', ATIVO: 'Ativo', RECUSADO: 'Recusado', REVOGADO: 'Revogado', CANCELADO: 'Cancelado',
};

const TERCEIROS: Array<{ value: TerceirosConsomem; label: string }> = [
  { value: 'NAO_INFORMADO', label: 'Não informado (bloqueia consultas)' },
  { value: 'NAO_CONSOMEM', label: 'Nenhum outro sistema consome a cota desta raiz' },
  { value: 'CONSOMEM', label: 'Outro sistema consome a cota (bloqueia consultas)' },
];

/** Módulos por órgão (ambiente escolhido), credencial só-gravação, vínculo do workspace à raiz e o que está desabilitado. */
export const AbaConfiguracao: React.FC<AbaProps & { onConfig: (c: ConfigApuracao) => void }> = ({
  api, companyId, ambiente, config, perms, recarregarEstado, showToast, onConfig,
}) => {
  const editar = podeConfigurar(perms);
  const vinculo = config.vinculos[ambiente];
  const [pedindo, setPedindo] = useState(false);
  const [confRaiz, setConfRaiz] = useState('');
  const [encerrar, setEncerrar] = useState(false);
  const [motivo, setMotivo] = useState('');
  const [ocupado, setOcupado] = useState(false);

  const aplicar = async (fn: () => Promise<ConfigApuracao | VinculoRaiz>, ok: string) => {
    setOcupado(true);
    try {
      const r = await fn();
      if ((r as ConfigApuracao).modulos) onConfig(r as ConfigApuracao);
      else onConfig(await api.getConfig(companyId));
      showToast(ok, 'success');
      await recarregarEstado();
      return true;
    } catch (err) {
      showToast(mensagemErro(err), 'error');
      return false;
    } finally {
      setOcupado(false);
    }
  };

  return (
    <div className="pf-stack">
      <Notice variant="warning" title="Integração oficial bloqueada nesta versão">{config.aviso}</Notice>
      <ScreenSection title="Vínculo do workspace à raiz do CNPJ"
        description={<>Raiz <Mono>{config.cnpj_raiz}</Mono>. Só um workspace por raiz e ambiente; o SUPER_ADMIN valida cada pedido.</>}>
        {vinculo ? (
          <div className="pf-stack" style={{ gap: '0.35rem' }}>
            <LinhaRotulo rotulo="Situação"><Badge status={vinculo.status === 'ATIVO' ? 'AUTHORIZED' : 'PROCESSING'} customLabel={NOME_VINCULO[vinculo.status]} size="sm" /></LinhaRotulo>
            <LinhaRotulo rotulo="Pedido em">{dataHora(vinculo.solicitado_em)}</LinhaRotulo>
            {vinculo.decidido_em && <LinhaRotulo rotulo="Decidido em">{dataHora(vinculo.decidido_em)}</LinhaRotulo>}
            {podePedirVinculo(perms) && (
              <div><Button size="sm" variant="outline" onClick={() => { setMotivo(''); setEncerrar(true); }}>
                {vinculo.status === 'PENDENTE' ? 'Cancelar pedido' : 'Encerrar vínculo'}
              </Button></div>
            )}
          </div>
        ) : podePedirVinculo(perms) ? (
          <Button size="sm" onClick={() => { setConfRaiz(''); setPedindo(true); }}>Pedir vínculo à raiz</Button>
        ) : <p style={{ fontSize: '0.8125rem', margin: 0 }}>Sem vínculo. Pedir exige as permissões "Administrar" e "Configurar apuração".</p>}
        {config.historico_vinculos.length > 0 && (
          <details style={{ marginTop: '0.75rem', fontSize: '0.8125rem' }}>
            <summary>Histórico de vínculos</summary>
            <ul>{config.historico_vinculos.map((v) => (
              <li key={v.id}>{v.ambiente} · {NOME_VINCULO[v.status]} · {dataHora(v.solicitado_em)}{v.motivo ? ` · ${v.motivo}` : ''}</li>
            ))}</ul>
          </details>
        )}
      </ScreenSection>

      {config.modulos.filter((m) => m.ambiente === ambiente).map((m) => (
        <CartaoModulo key={`${m.orgao}-${m.ambiente}`} modulo={m} editar={editar} ocupado={ocupado} raiz={config.cnpj_raiz}
          salvar={(body) => aplicar(() => api.salvarModulo(companyId, m.orgao, m.ambiente, body), 'Módulo salvo.')}
          salvarCredencial={(cid, seg, conf) => aplicar(() => api.salvarCredencial(companyId, m.ambiente,
            { client_id: cid, client_secret: seg, confirmation_cnpj_raiz: conf }), 'Credencial gravada (cifrada; não é exibida de volta).')}
          removerCredencial={() => aplicar(() => api.removerCredencial(companyId, m.ambiente), 'Credencial removida.')} />
      ))}

      <ScreenSection title="Funções desabilitadas nesta versão" description="Dependem de contratos externos incompletos ou não autorizados.">
        <ul style={{ margin: 0, paddingLeft: '1.25rem', fontSize: '0.8125rem' }}>
          {config.funcoes_desabilitadas.map((f) => <li key={f.funcao} style={{ marginBottom: '0.35rem' }}><strong>{f.titulo}</strong>: {f.motivo}</li>)}
        </ul>
      </ScreenSection>

      <Modal isOpen={pedindo} onClose={() => setPedindo(false)} title="Pedir vínculo à raiz"
        description="O pedido fica pendente até o SUPER_ADMIN validar. Confirme digitando a raiz (8 primeiros caracteres do CNPJ)."
        footer={<>
          <Button variant="ghost" onClick={() => setPedindo(false)}>Voltar</Button>
          <Button disabled={!confirmacaoRaizOk(confRaiz, config.cnpj_raiz)} isLoading={ocupado} onClick={async () => {
            if (await aplicar(() => api.pedirVinculo(companyId, ambiente, { company_id: companyId, cnpj: config.cnpj, cnpj_raiz: config.cnpj_raiz }), 'Pedido de vínculo enviado.')) setPedindo(false);
          }}>Pedir vínculo</Button>
        </>}>
        <Input label="Raiz do CNPJ" value={confRaiz} onChange={(e) => setConfRaiz(e.target.value)} maxLength={10} autoComplete="off" />
      </Modal>

      <Modal isOpen={encerrar} onClose={() => setEncerrar(false)} title={vinculo?.status === 'PENDENTE' ? 'Cancelar pedido de vínculo' : 'Encerrar vínculo'}
        description="Os dados já carregados ficam preservados; novas consultas param."
        footer={<>
          <Button variant="ghost" onClick={() => setEncerrar(false)}>Voltar</Button>
          <Button variant="danger" disabled={motivo.trim().length < 3} isLoading={ocupado} onClick={async () => {
            if (vinculo && await aplicar(() => api.encerrarVinculo(companyId, vinculo.id, motivo.trim()), 'Vínculo encerrado.')) setEncerrar(false);
          }}>Confirmar</Button>
        </>}>
        <Input label="Motivo" value={motivo} onChange={(e) => setMotivo(e.target.value)} maxLength={300} />
      </Modal>
    </div>
  );
};

const CartaoModulo: React.FC<{
  modulo: ModuloApuracao; editar: boolean; ocupado: boolean; raiz: string;
  salvar: (b: { habilitado: boolean; consulta_automatica: boolean; terceiros_consomem: TerceirosConsomem; version: number }) => Promise<boolean>;
  salvarCredencial: (cid: string, seg: string, conf: string) => Promise<boolean>;
  removerCredencial: () => Promise<boolean>;
}> = ({ modulo: m, editar, ocupado, raiz, salvar, salvarCredencial, removerCredencial }) => {
  const [hab, setHab] = useState(m.habilitado);
  const [auto, setAuto] = useState(m.consulta_automatica);
  const [terc, setTerc] = useState<TerceirosConsomem>(m.terceiros_consomem);
  const [cid, setCid] = useState('');
  const [seg, setSeg] = useState('');
  const [conf, setConf] = useState('');
  const sujo = hab !== m.habilitado || auto !== m.consulta_automatica || terc !== m.terceiros_consomem;

  return (
    <ScreenSection title={`${m.orgao_nome} · ${m.ambiente_nome}`}
      description={m.orgao === 'CBS'
        ? (m.pronto_para_consultar ? <Badge status="AUTHORIZED" customLabel="Pronto para consultar" size="sm" /> : <Badge status="DRAFT" customLabel="Não consulta" size="sm" />)
        : (m.importacao_arquivo ? <Badge status="AUTHORIZED" customLabel="Importação de arquivo liberada" size="sm" /> : <Badge status="DRAFT" customLabel="Importação bloqueada" size="sm" />)}>
      <div className="pf-stack" style={{ gap: '0.75rem' }}>
        <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', fontSize: '0.875rem' }}>
          <input type="checkbox" checked={hab} disabled={!editar} onChange={(e) => setHab(e.target.checked)} /> Módulo habilitado neste workspace
        </label>
        {m.orgao === 'CBS' && (
          <>
            <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', fontSize: '0.875rem' }}>
              <input type="checkbox" checked={auto} disabled={!editar} onChange={(e) => setAuto(e.target.checked)} /> Consulta automática (uma por API a cada 20 h, dentro da cota)
            </label>
            <Select label="Outros sistemas consomem a cota desta raiz?" value={terc} disabled={!editar}
              onChange={(e) => setTerc(e.target.value as TerceirosConsomem)} options={TERCEIROS} />
          </>
        )}
        {editar && (
          <div><Button size="sm" disabled={!sujo} isLoading={ocupado}
            onClick={() => salvar({ habilitado: hab, consulta_automatica: m.orgao === 'CBS' && auto, terceiros_consomem: terc, version: m.version })}>Salvar módulo</Button></div>
        )}
        {m.bloqueios.length > 0 && (
          <div>
            <strong style={{ fontSize: '0.8125rem' }}>{m.orgao === 'CBS' ? 'Por que não consulta' : 'Situação'}</strong>
            <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem', fontSize: '0.8125rem' }}>
              {m.bloqueios.map((b) => <li key={b.code}>{b.message}</li>)}
            </ul>
          </div>
        )}
        {m.orgao === 'CBS' && m.credencial && (
          <div className="pf-stack" style={{ gap: '0.5rem', borderTop: '1px solid var(--color-border)', paddingTop: '0.75rem' }}>
            <strong style={{ fontSize: '0.875rem' }}>Credencial da RFB (só gravação)</strong>
            {m.credencial.presente ? (
              <LinhaRotulo rotulo="Cadastrada">
                impressão <Mono>{m.credencial.impressao}</Mono> · {dataHora(m.credencial.atualizada_em)}
              </LinhaRotulo>
            ) : <p style={{ fontSize: '0.8125rem', margin: 0 }}>Nenhuma credencial cadastrada.</p>}
            {editar && (
              <>
                <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <Input label="client_id" value={cid} onChange={(e) => setCid(e.target.value)} autoComplete="off" maxLength={200} />
                  <Input label="client_secret" type="password" value={seg} onChange={(e) => setSeg(e.target.value)} autoComplete="new-password" maxLength={500} />
                  <Input label="Confirme a raiz do CNPJ" value={conf} onChange={(e) => setConf(e.target.value)} autoComplete="off" maxLength={10} />
                </div>
                <div style={{ display: 'flex', gap: '0.5rem' }}>
                  <Button size="sm" disabled={!cid || !seg || !confirmacaoRaizOk(conf, raiz)} isLoading={ocupado} onClick={async () => {
                    if (await salvarCredencial(cid, seg, conf.replace(/[^0-9A-Za-z]/g, '').toUpperCase())) {
                      setCid('');
                      setSeg('');
                      setConf('');
                    }
                  }}>{m.credencial.presente ? 'Trocar credencial' : 'Gravar credencial'}</Button>
                  {m.credencial.presente && <Button size="sm" variant="outline" isLoading={ocupado} onClick={() => removerCredencial()}>Remover</Button>}
                </div>
                <p style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', margin: 0 }}>
                  O segredo é cifrado no conector e nunca volta à tela, a logs ou a exportações. Só a impressão (hash curto) é mostrada.
                </p>
              </>
            )}
          </div>
        )}
      </div>
    </ScreenSection>
  );
};
