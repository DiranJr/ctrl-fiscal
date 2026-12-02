"""Contrato RTC, sem rede externa, dados reais ou transmissão fiscal."""
import json
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError

from ctrl_common.problems import ProblemError
from ctrl_fiscal.rtc import RtcCalculation, RtcClassification, RtcClient, envelope


def calculation(**changes):
    return RtcCalculation.model_validate({
        'occurred_at': '2026-12-02T12:00:00-03:00', 'municipality': 1505536, 'uf': 'PA',
        'nbs': '101021100', 'cst': '000', 'cClassTrib': '000001', 'base': '100.10', **changes,
    })


def test_decimal_version_and_minimum_payload():
    def handler(request):
        payload = json.loads(request.content)
        assert request.url.path == '/api/calculadora/regime-geral'
        assert payload['itens'][0]['baseCalculo'] == '100.10'
        assert 'aliquotasNominais' not in payload['itens'][0]
        assert not {'cnpj', 'certificado', 'tomador'} & payload.keys()
        assert 'authorization' not in request.headers and 'cookie' not in request.headers
        return httpx.Response(200, content=b'{"total":{"vCBS":0.9000000000000001}}',
                              headers={'X-CALC-APP-VERSION': '1.7.3', 'X-CALC-DB-VERSION': '0061'})
    out = envelope(RtcClient('http://rtc/api/calculadora', transport=httpx.MockTransport(handler)).calculate(calculation()))
    assert out['purpose'] == 'CONFERENCE_ONLY'
    assert out['result']['data']['total']['vCBS'] == '0.9000000000000001'
    assert out['result']['app_version'] == '1.7.3'
    assert out['result']['db_version'] == '0061'


def test_classification_query_dates_and_boolean_not_replaced_by_http_200():
    calls = []
    def handler(request):
        calls.append(request)
        if request.method == 'POST':
            assert json.loads(request.content)['cTribNac'] == '070201'
            return httpx.Response(200, json={'valido': False})
        assert request.url.params.get('nbs') == '101021100'
        return httpx.Response(200, json=[])
    result = RtcClient('http://rtc', transport=httpx.MockTransport(handler)).classifications(
        RtcClassification(on='2026-12-02', nbs='101021100', cIndOp='020201', cClassTrib='200046', cTribNac='070201'))
    assert len(calls) == 3 and result['validation']['data']['valido'] is False
    assert calls[0].url.params['dataOcorrenciaFatoGerador'] == '2026-12-02'
    assert calls[1].url.params['data'] == '2026-12-02'


@pytest.mark.parametrize('status', [302, 400, 404, 422, 500])
def test_upstream_failure_is_not_success_or_zero(status):
    client = RtcClient('http://rtc', transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    with pytest.raises(ProblemError):
        client.calculate(calculation())


# ids curtos: o parâmetro de 2 MB viraria o nome do teste (caminho longo demais no Windows).
@pytest.mark.parametrize('response', [b'not-json', b'null', b'NaN', b'x' * 2_000_001],
                         ids=['not-json', 'null', 'nan', 'over-2mb'])
def test_invalid_and_large_responses(response):
    client = RtcClient('http://rtc', transport=httpx.MockTransport(lambda r: httpx.Response(200, content=response)))
    with pytest.raises(ProblemError):
        client.calculate(calculation())


def test_timeout():
    def fail(request):
        raise httpx.ReadTimeout('timeout', request=request)
    with pytest.raises(ProblemError):
        RtcClient('http://rtc', transport=httpx.MockTransport(fail)).calculate(calculation())


def test_nominal_rates_only_from_2027_no_automatic_extension():
    rates = {'cbs': '8.8', 'ibsEstadual': '0.05', 'ibsMunicipal': '0.05'}
    with pytest.raises(ValidationError):
        calculation(nominal_rates=rates)
    with pytest.raises(ValidationError):
        calculation(occurred_at='2027-01-01T12:00:00-03:00')
    assert calculation(occurred_at='2027-01-01T12:00:00-03:00', nominal_rates=rates).nominal_rates.cbs == Decimal('8.8')


@pytest.mark.parametrize('changes', [{'occurred_at': '2026-12-02T12:00:00'}, {'base': '-1'},
    {'base': '0.001'}, {'base': 'NaN'}, {'nbs': '1.0102.11.00'}, {'uf': 'ZZ'}, {'url': 'http://evil'}])
def test_invalid_inputs(changes):
    with pytest.raises(ValidationError):
        calculation(**changes)


def test_partial_validation_pair_rejected():
    with pytest.raises(ValidationError):
        RtcClassification(on='2026-12-02', nbs='101021100', cIndOp='020201')


def test_routes_disabled_and_workspace_authorization(stack, world):
    base = f"/api/fiscal/v1/companies/{world['a']}/rtc/classifications"
    body = {'on': '2026-12-02', 'nbs': '101021100'}
    assert stack.fiscal.post(base, json=body).status_code == 401
    assert stack.fiscal.post(base, headers=world['hb'], json=body).status_code == 403
    response = stack.fiscal.post(base, headers=world['ha'], json=body)
    assert response.status_code == 503 and response.json()['code'] == 'RTC_DISABLED'


def test_authorized_response_is_read_only_and_not_cached_between_workspaces(stack, world, monkeypatch):
    from ctrl_fiscal.api import routes
    class Calculator:
        def classifications(self, body):
            return {'data': {'nbs': body.nbs, 'value': Decimal('0.10')}}
    monkeypatch.setattr(routes, '_rtc', lambda request: Calculator())
    body = {'on': '2026-12-02', 'nbs': '101021100'}
    for company, headers in [(world['a'], world['ha']), (world['b'], world['hb'])]:
        result = stack.fiscal.post(f'/api/fiscal/v1/companies/{company}/rtc/classifications', headers=headers, json=body)
        assert result.status_code == 200, result.text
        assert result.json()['result']['data']['value'] == '0.10'
        assert result.json()['purpose'] == 'CONFERENCE_ONLY'


def test_rates_have_at_most_four_decimals():
    ok = {'cbs': '8.8000', 'ibsEstadual': '0.0500', 'ibsMunicipal': '0.0001'}
    assert calculation(occurred_at='2027-01-01T12:00:00-03:00', nominal_rates=ok).nominal_rates.ibsMunicipal == Decimal('0.0001')
    for bad in ({**ok, 'cbs': '8.80001'}, {**ok, 'ibsEstadual': '100.0001'}):
        with pytest.raises(ValidationError):
            calculation(occurred_at='2027-01-01T12:00:00-03:00', nominal_rates=bad)


def test_fraction_of_second_rejected_and_sent_without_fraction():
    with pytest.raises(ValidationError):
        calculation(occurred_at='2026-12-02T12:00:00.5-03:00')
    sent = []
    def handler(request):
        sent.append(json.loads(request.content)['dhFatoGerador'])
        return httpx.Response(200, json={})
    RtcClient('http://rtc', transport=httpx.MockTransport(handler)).calculate(
        calculation(occurred_at='2026-12-02T12:00:00.000-03:00'))
    assert sent == ['2026-12-02T12:00:00-03:00']


def test_rejection_reason_is_shown_sanitized():
    body = {'type': 'about:blank', 'title': 'Erro de validação', 'status': 422,
            'detail': 'cClassTrib 000001 não aplicável ao CST 200\x00 na data informada', 'trace': 'segredo'}
    client = RtcClient('http://rtc', transport=httpx.MockTransport(
        lambda r: httpx.Response(422, json=body, headers={'content-type': 'application/problem+json'})))
    with pytest.raises(ProblemError) as exc:
        client.calculate(calculation())
    assert exc.value.code == 'RTC_INPUT_REJECTED'
    assert 'cClassTrib 000001 não aplicável ao CST 200' in exc.value.detail and '\x00' not in exc.value.detail
    assert 'segredo' not in exc.value.detail
    assert exc.value.errors[0]['code'] == 'RTC_HTTP_422'
    huge = RtcClient('http://rtc', transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={'detail': 'x' * 5000})))
    with pytest.raises(ProblemError) as exc:
        huge.calculate(calculation())
    assert len(exc.value.errors[0]['message']) == 300
    plain = RtcClient('http://rtc', transport=httpx.MockTransport(lambda r: httpx.Response(404, content=b'<html>')))
    with pytest.raises(ProblemError) as exc:
        plain.calculate(calculation())
    assert exc.value.errors[0]['message'] == 'Recusa sem motivo informado pela calculadora.'
