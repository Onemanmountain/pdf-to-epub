# -*- coding: utf-8 -*-
"""Gradio launcher for pdf-to-epub; keeps CLI spending gates intact."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlparse

from engine.v060 import __version__
from engine.v060.review_config import resolve_review

REPO = Path(__file__).resolve().parent
LOCAL_CONFIG = REPO / 'review_config.local.json'
_SCREEN_WORKERS_DEFAULT = 3
_CLOUD_DEFAULTS = {
    'max_calls': 120,
    'output_token_budget': 200000,
    'per_call_output_tokens': 2048,
    'image_max_edge': 1600,
    'timeout': 180,
}


def _path(value):
    return str(value or '').strip().strip('"').strip("'")


def _integer(value, name, minimum=0):
    if isinstance(value, bool):
        raise ValueError(name + '必须是整数')
    try:
        number = int(value)
        if float(value) != number or number < minimum:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError(name + f'必须是 >= {minimum} 的整数') from None
    return number


def _optional_int(value, name, minimum=0, maximum=None):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    text = value.strip() if isinstance(value, str) else value
    parsed = _integer(text, name, minimum=minimum)
    if maximum is not None and parsed > maximum:
        raise ValueError(f'{name}必须在 {minimum}-{maximum} 之间')
    return parsed


def _valid_http_url(url):
    text = str(url or '').strip().rstrip('/')
    parsed = urlparse(text)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('请填写有效的云端接口地址（须以 http:// 或 https:// 开头）')
    return text


def _read_json_dict(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _hermes_available(config_provider=None, hermes_home=None):
    if config_provider == 'nous':
        return True
    target = Path(hermes_home) if hermes_home is not None else (Path.home() / '.hermes')
    return target.is_dir()


def _positive_int_or(value, fallback):
    if isinstance(value, bool):
        return fallback
    try:
        parsed = int(value)
        return parsed if float(value) == parsed and parsed >= 1 else fallback
    except (TypeError, ValueError, OverflowError):
        return fallback


def _budget_placeholders(mode, cloud_provider='openai_compat', *, config_path=None, repo_config_path=None):
    """Return concrete default-value placeholders matching the active mode and config file."""
    if mode == 'offline':
        return ('离线模式无需设置', '离线模式无需设置', '离线模式无需设置')
    if mode == 'ollama':
        repo_cfg = Path(repo_config_path) if repo_config_path else (REPO / 'review_config.json')
        data = _read_json_dict(repo_cfg) if repo_cfg.is_file() else None
        budget = (data or {}).get('local_budget') if isinstance((data or {}).get('local_budget'), dict) else {}
        calls = _positive_int_or(budget.get('max_calls'), 64)
        total = _positive_int_or(budget.get('output_token_budget'), 131072)
        per_call = _positive_int_or(budget.get('per_call_output_tokens'), 2048)
        return (f'留空默认 {calls}', f'留空默认 {total}', f'留空默认 {per_call}')
    location = Path(config_path) if config_path else LOCAL_CONFIG
    data = _read_json_dict(location) if location.is_file() else None
    section_name = 'external' if cloud_provider == 'nous' else 'openai_compat'
    opts = (data or {}).get(section_name) if isinstance((data or {}).get(section_name), dict) else {}
    calls = _positive_int_or(opts.get('max_calls'), _CLOUD_DEFAULTS['max_calls'])
    total = _positive_int_or(opts.get('output_token_budget'), _CLOUD_DEFAULTS['output_token_budget'])
    per_call = _positive_int_or(opts.get('per_call_output_tokens'), _CLOUD_DEFAULTS['per_call_output_tokens'])
    return (f'留空默认 {calls}', f'留空默认 {total}', f'留空默认 {per_call}')


def load_local_cloud_defaults(config_path=None, *, hermes_home=None):
    """Inspect local cloud settings for UI defaults without exposing raw keys or internal labels."""
    location = Path(config_path) if config_path else LOCAL_CONFIG
    data = _read_json_dict(location) if location.is_file() else None
    ollama_section = (data or {}).get('ollama') if isinstance((data or {}).get('ollama'), dict) else {}
    ollama_model = str(ollama_section.get('model') or 'qwen2.5vl:7b').strip() or 'qwen2.5vl:7b'
    provider = data.get('provider') if data else None
    hermes_ok = _hermes_available(provider, hermes_home=hermes_home)

    result = {
        'exists': data is not None,
        'provider': None,
        'cloud_provider': 'openai_compat',
        'hermes_available': hermes_ok,
        'default_mode': 'ollama',
        'base_url': '',
        'has_saved_key': False,
        'api_key_env': '',
        'env_key_detected': False,
        'model': '',
        'screen_enabled': True,
        'screen_model': '',
        'screen_min_confidence': 'high',
        'screen_max_candidates': '',
        'max_workers': _SCREEN_WORKERS_DEFAULT,
        'ollama_model': ollama_model,
        'status_markdown': '填写 OpenAI 兼容接口地址、密钥和视觉模型即可启用云端处理；设置仅保存在本机。',
    }
    if not data:
        result['budget_placeholders'] = _budget_placeholders(result['default_mode'], result['cloud_provider'], config_path=location)
        return result

    screen = data.get('text_screen') if isinstance(data.get('text_screen'), dict) else {}
    if screen:
        result['screen_enabled'] = bool(screen.get('enabled', True))
        if screen.get('model'):
            result['screen_model'] = str(screen['model']).strip()
        if screen.get('min_confidence') in ('high', 'medium'):
            result['screen_min_confidence'] = screen['min_confidence']
        if 'max_candidates' in screen:
            cap = screen['max_candidates']
            result['screen_max_candidates'] = '0' if cap is None else str(cap)

    if provider == 'openai_compat' and isinstance(data.get('openai_compat'), dict):
        opts = data['openai_compat']
        enabled = opts.get('enabled', True) is True
        api_key = str(opts.get('api_key') or '').strip()
        api_key_env = str(opts.get('api_key_env') or '').strip()
        env_detected = bool(api_key_env and str(os.environ.get(api_key_env) or '').strip())
        workers = opts.get('max_workers', _SCREEN_WORKERS_DEFAULT)
        try:
            workers = _integer(workers, '并发工作数', minimum=1)
        except ValueError:
            workers = _SCREEN_WORKERS_DEFAULT
        result.update({
            'provider': 'openai_compat',
            'cloud_provider': 'openai_compat',
            'default_mode': 'cloud' if enabled else 'ollama',
            'base_url': str(opts.get('base_url') or '').strip(),
            'has_saved_key': bool(api_key),
            'api_key_env': api_key_env,
            'env_key_detected': env_detected,
            'model': str(opts.get('model') or '').strip(),
            'max_workers': min(max(workers, 1), 8),
        })
        if api_key:
            result['status_markdown'] = '已读取本机保存的云端接口配置；密钥已隐藏，留空即可直接沿用。'
        elif api_key_env:
            env_hint = '已检测到有效环境变量' if env_detected else f'当前尚未设置环境变量 `{api_key_env}`，也可直接在下方输入密钥'
            result['status_markdown'] = f'已配置通过环境变量 `{api_key_env}` 读取密钥（{env_hint}）。'
    elif provider == 'nous' and isinstance(data.get('external'), dict) and data['external'].get('enabled') is True:
        opts = data['external']
        workers = opts.get('max_workers', _SCREEN_WORKERS_DEFAULT)
        try:
            workers = _integer(workers, '并发工作数', minimum=1)
        except ValueError:
            workers = _SCREEN_WORKERS_DEFAULT
        result.update({
            'provider': 'nous',
            'cloud_provider': 'nous',
            'default_mode': 'cloud',
            'has_saved_key': True,
            'model': str(opts.get('model') or '').strip(),
            'max_workers': min(max(workers, 1), 8),
            'status_markdown': '复用本机 Hermes 登录凭据，无需填写接口地址与密钥；直接调整下方模型名称即可保存或开始转换。',
        })
    result['budget_placeholders'] = _budget_placeholders(result['default_mode'], result['cloud_provider'], config_path=location)
    return result


def save_cloud_config(base_url, api_key, model, *, screen_enabled=True, screen_model='',
                      max_workers=3, max_calls=None, output_token_budget=None,
                      per_call_output_tokens=None, screen_max_candidates=None,
                      screen_min_confidence='high', global_toc=True,
                      cloud_provider='openai_compat', config_path=None):
    """Validate and save cloud review configuration locally (OpenAI-compat or Hermes-Nous)."""
    if cloud_provider not in ('openai_compat', 'nous'):
        raise ValueError('未知云端连接方式')
    clean_model = str(model or '').strip()
    if not clean_model:
        example = 'openai/gpt-6.2-sol' if cloud_provider == 'nous' else 'gpt-4o'
        raise ValueError(f'请填写云端视觉模型名称（例如 {example}）')
    workers = _optional_int(max_workers, '并发处理数', minimum=1, maximum=8)
    workers = _SCREEN_WORKERS_DEFAULT if workers is None else workers

    calls = _optional_int(max_calls, '请求次数上限', minimum=1) or _CLOUD_DEFAULTS['max_calls']
    total_tokens = _optional_int(output_token_budget, '输出词元总预算', minimum=1) or _CLOUD_DEFAULTS['output_token_budget']
    per_call = _optional_int(per_call_output_tokens, '单次输出上限', minimum=1) or _CLOUD_DEFAULTS['per_call_output_tokens']

    raw_cap = _optional_int(screen_max_candidates, '最大错字筛查候选数', minimum=0, maximum=1000)
    if raw_cap is None:
        cap_value = 200
    elif raw_cap == 0:
        cap_value = None
    else:
        cap_value = raw_cap

    confidence = screen_min_confidence if screen_min_confidence in ('high', 'medium') else 'high'
    location = Path(config_path) if config_path else LOCAL_CONFIG
    existing = _read_json_dict(location) if location.is_file() else None
    clean_screen_model = str(screen_model or '').strip() or clean_model

    payload = {'provider': cloud_provider, 'global_toc': bool(global_toc)}
    if cloud_provider == 'nous':
        existing_ext = (existing or {}).get('external') if isinstance((existing or {}).get('external'), dict) else {}
        ext_calls = calls if max_calls is not None else (_optional_int(existing_ext.get('max_calls'), '请求次数上限', minimum=1) or calls)
        ext_tokens = total_tokens if output_token_budget is not None else (_optional_int(existing_ext.get('output_token_budget'), '输出词元总预算', minimum=1) or total_tokens)
        ext_per_call = per_call if per_call_output_tokens is not None else (_optional_int(existing_ext.get('per_call_output_tokens'), '单次输出上限', minimum=1) or per_call)
        external_section = {
            'enabled': True,
            'model': clean_model,
            'text_model': clean_model,
            'reasoning_effort': existing_ext.get('reasoning_effort', 'low'),
            'max_workers': workers,
            'max_calls': ext_calls,
            'output_token_budget': ext_tokens,
            'per_call_output_tokens': ext_per_call,
            'image_max_edge': existing_ext.get('image_max_edge', _CLOUD_DEFAULTS['image_max_edge']),
            'timeout': existing_ext.get('timeout', _CLOUD_DEFAULTS['timeout']),
            'use_compact_protocol': bool(existing_ext.get('use_compact_protocol', True)),
        }
        for extra_key in ('hermes_root', 'hermes_python'):
            if existing_ext.get(extra_key):
                external_section[extra_key] = existing_ext[extra_key]
        payload['external'] = external_section
        if existing and isinstance(existing.get('openai_compat'), dict):
            payload['openai_compat'] = existing['openai_compat']
    else:
        clean_url = _valid_http_url(base_url)
        clean_key = str(api_key or '').strip()
        existing_compat = (existing or {}).get('openai_compat') if isinstance((existing or {}).get('openai_compat'), dict) else {}
        cred_fields = {}
        if clean_key:
            cred_fields['api_key'] = clean_key
        elif str(existing_compat.get('api_key') or '').strip():
            cred_fields['api_key'] = str(existing_compat['api_key']).strip()
        elif str(existing_compat.get('api_key_env') or '').strip():
            cred_fields['api_key_env'] = str(existing_compat['api_key_env']).strip()
        else:
            raise ValueError('请填写云端接口密钥（API Key）')
        payload['openai_compat'] = {
            'enabled': True,
            'base_url': clean_url,
            **cred_fields,
            'model': clean_model,
            'text_model': clean_model,
            'reasoning_effort': existing_compat.get('reasoning_effort', 'low'),
            'max_workers': workers,
            'max_calls': calls,
            'output_token_budget': total_tokens,
            'per_call_output_tokens': per_call,
            'image_max_edge': existing_compat.get('image_max_edge', _CLOUD_DEFAULTS['image_max_edge']),
            'timeout': existing_compat.get('timeout', _CLOUD_DEFAULTS['timeout']),
            'use_compact_protocol': bool(existing_compat.get('use_compact_protocol', True)),
        }
        if existing and isinstance(existing.get('external'), dict):
            payload['external'] = existing['external']

    payload['text_screen'] = {
        'enabled': bool(screen_enabled),
        'provider': cloud_provider,
        'model': clean_screen_model,
        'reasoning_effort': 'none',
        'min_confidence': confidence,
        'max_candidates': cap_value,
        'max_workers': workers,
    }
    if existing and isinstance(existing.get('ollama'), dict):
        payload['ollama'] = existing['ollama']
    if existing and isinstance(existing.get('local_budget'), dict):
        payload['local_budget'] = existing['local_budget']

    location.parent.mkdir(parents=True, exist_ok=True)
    location.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if cloud_provider == 'nous':
        return '✅ 本机 Hermes 云端通道配置已保存（直接复用 Hermes 登录凭据）。'
    return '✅ 云端配置已保存至本机（仅保存在当前计算机，不会上传至代码仓库）。'


def build_command(input_folder='', pdf='', title='', author='', outdir='', review=None,
                  max_calls=None, output_token_budget=None, input_token_estimate_budget=None,
                  sample_pages=3, *, python=None, engine='v060', model=None,
                  per_call_output_tokens=None, review_config=None, text_screen=None, max_workers=None,
                  markdown_only=False, global_toc=True, punctuation_normalize=True,
                  screen_model=None, screen_max_candidates=None, screen_min_confidence=None):
    """Validate launch intent without importing an inference client or Gradio."""
    folder, pdf = _path(input_folder), _path(pdf)
    if not folder and not pdf:
        raise ValueError('请选择 PDF 文件，或在高级选项中填写已有解析目录')
    if folder and not Path(folder).is_dir():
        raise ValueError('指定的解析目录不存在')
    if pdf and not Path(pdf).is_file():
        raise ValueError('指定的 PDF 文件不存在')
    if review not in (None, '', 'config', 'offline', 'ollama', 'nous', 'openai_compat'):
        raise ValueError('未知复核模式')
    if engine not in ('v060', 'v050'):
        raise ValueError('未知引擎版本')
    if engine == 'v050' and review in (None, '', 'config'):
        review = 'offline'
    if text_screen in (None, '', 'config'):
        screen_flag = None
    elif text_screen in (True, 'on'):
        screen_flag = True
    elif text_screen in (False, 'off'):
        screen_flag = False
    else:
        raise ValueError('未知文本异常筛查选项')
    workers = _optional_int(max_workers, '并发工作数', minimum=1, maximum=8)
    samples = _integer(sample_pages, '抽样页数')
    calls = _optional_int(max_calls, '请求次数上限', minimum=0)
    tokens = _optional_int(output_token_budget, '输出 token 总预算', minimum=0)
    per_call = _optional_int(per_call_output_tokens, '单次输出 token 上限', minimum=1)
    estimate = _optional_int(input_token_estimate_budget, '输入 token 估算预算', minimum=0)
    screen_cap = _optional_int(screen_max_candidates, '最大错字筛查候选数', minimum=0, maximum=1000)
    if screen_min_confidence not in (None, '', 'high', 'medium'):
        raise ValueError('错字筛查严格度必须是 high 或 medium')
    clean_screen_conf = screen_min_confidence if screen_min_confidence in ('high', 'medium') else None
    clean_screen_model = str(screen_model).strip() if screen_model and str(screen_model).strip() else None

    settings = resolve_review(
        _path(review_config) or None,
        review=review if review not in ('', 'config') else None,
        model=str(model).strip() if model and str(model).strip() else None,
        max_calls=calls,
        output_token_budget=tokens,
        input_token_estimate_budget=estimate,
        per_call_output_tokens=per_call,
        text_screen=screen_flag if engine == 'v060' else None,
        screen_model=clean_screen_model if engine == 'v060' else None,
        screen_max_candidates=screen_cap if engine == 'v060' else None,
        screen_min_confidence=clean_screen_conf if engine == 'v060' else None,
    )
    review = settings['provider']
    if engine == 'v050' and review != 'offline':
        raise ValueError('兼容旧版引擎仅支持 offline 模式；日常模型复核请使用默认引擎')
    source = Path(pdf or folder).resolve()
    title = str(title or '').strip() or (source.stem if pdf else source.name)
    output_source = Path(folder).resolve() if folder else source
    output_name = (output_source.name if folder else source.stem) + '-' + engine
    output = Path(_path(outdir)).resolve() if _path(outdir) else output_source.with_name(output_name)
    if folder and (output == output_source or output_source in output.parents or output in output_source.parents):
        raise ValueError('输出目录必须与原始解析目录分开，不能互相包含')
    executable = python or sys.executable
    cmd = [executable, '-m', 'engine', '--engine', engine, '--outdir', str(output), '--title', title,
           '--author', str(author or ''), '--review', review, '--sample-pages', str(samples)]
    if folder:
        cmd += ['--input', str(Path(folder).resolve())]
    if pdf:
        cmd += ['--pdf', str(Path(pdf).resolve())]
    if markdown_only:
        cmd.append('--markdown-only')
    if review_config and engine == 'v060':
        cmd += ['--review-config', str(Path(_path(review_config)).resolve())]
    if engine == 'v060':
        if not global_toc:
            cmd.append('--no-global-toc')
        if not punctuation_normalize:
            cmd.append('--no-punctuation-normalize')
        if screen_flag is True:
            cmd.append('--text-screen')
        elif screen_flag is False:
            cmd.append('--no-text-screen')
        if clean_screen_model:
            cmd += ['--screen-model', clean_screen_model]
        if screen_cap is not None:
            cmd += ['--screen-max-candidates', str(screen_cap)]
        if clean_screen_conf:
            cmd += ['--screen-min-confidence', clean_screen_conf]
        if workers is not None:
            cmd += ['--max-workers', str(workers)]
    if review != 'offline':
        cmd += ['--max-calls', str(settings['max_calls']), '--output-token-budget', str(settings['output_token_budget']),
                '--model', settings['model'], '--per-call-output-tokens', str(settings['per_call_output_tokens'])]
        if settings['input_token_estimate_budget'] is not None:
            cmd += ['--input-token-estimate-budget', str(settings['input_token_estimate_budget'])]
    return cmd


def run_pipeline(input_folder, pdf, title, author, outdir, review, max_calls,
                 output_token_budget, input_token_estimate_budget, sample_pages,
                 engine='v060', model=None, per_call_output_tokens=None, review_config=None,
                 text_screen='config', max_workers=None, markdown_only=False,
                 global_toc=True, punctuation_normalize=True, screen_model=None,
                 screen_max_candidates=None, screen_min_confidence=None):
    try:
        cmd = build_command(
            input_folder, pdf, title, author, outdir, review, max_calls,
            output_token_budget, input_token_estimate_budget, sample_pages,
            engine=engine, model=model, per_call_output_tokens=per_call_output_tokens,
            review_config=review_config, text_screen=text_screen, max_workers=max_workers,
            markdown_only=markdown_only, global_toc=global_toc,
            punctuation_normalize=punctuation_normalize, screen_model=screen_model,
            screen_max_candidates=screen_max_candidates, screen_min_confidence=screen_min_confidence,
        )
    except ValueError as exc:
        yield '[X] ' + str(exc), None, None, None
        return
    log = '$ ' + subprocess.list2cmdline(cmd) + '\n'
    yield log, None, None, None
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
    env.pop('PYTHONPATH', None)
    markdown = epub = report = None
    summary = None
    exit_code = None
    try:
        with subprocess.Popen(cmd, cwd=REPO, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace') as proc:
            for line in proc.stdout:
                log += line
                try:
                    event = json.loads(line)
                except (ValueError, TypeError):
                    event = None
                if isinstance(event, dict) and event.get('schema') == 'pdf_to_epub_result_v1':
                    summary = event
                    actual = event.get('outputs', {})
                    markdown, epub, report = actual.get('markdown'), actual.get('epub'), event.get('job')
                elif line.startswith('[done] Markdown -> '):
                    markdown = line.split('->', 1)[1].strip()
                elif line.startswith('[done] EPUB -> '):
                    epub = line.split('->', 1)[1].strip()
                elif line.startswith('转换报告 -> '):
                    report = line.split('->', 1)[1].strip()
                yield log, None, None, None
            proc.wait()
            exit_code = proc.returncode
            log += f'\n[exit] {proc.returncode}\n'
    except OSError as exc:
        log += '[X] 无法启动转换：' + str(exc) + '\n'
    if report is None:
        candidate = Path(cmd[cmd.index('--outdir') + 1]) / 'job.json'
        if candidate.is_file():
            report = str(candidate)
    # v050 fallback emits paths as text; its receipt still carries actual status/costs.
    if summary is None and report and Path(report).is_file():
        try:
            summary = json.loads(Path(report).read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            pass
    if summary and exit_code == 0:
        pending = summary.get('pending_review_count', len(summary.get('pending_review', [])))
        costs = summary.get('costs', {})
        new_calls = costs.get('new_project_api_calls', costs.get('project_api_calls', 'unknown'))
        total_calls = costs.get('project_api_calls', 'unknown')
        if 'model_calls' in costs:
            extra = ''
            if costs.get('known_tokens') is not None:
                extra += f"; known_tokens={costs['known_tokens']}"
            if costs.get('text_screen_calls'):
                extra += f"; text_screen_calls={costs['text_screen_calls']}"
            log += (f"[result] status={summary.get('status', 'unknown')}; pending={pending}; "
                    f"new_model_calls={costs.get('new_model_calls', 'unknown')}; model_calls={costs['model_calls']}; "
                    f"local_model_calls={costs.get('local_model_calls', 'unknown')}; "
                    f"external_api_calls={costs.get('external_api_calls', 'unknown')}{extra}\n")
        else:
            log += f"[result] status={summary.get('status', 'unknown')}; pending={pending}; new_api_calls={new_calls}; recorded_api_calls={total_calls}\n"
        origin = summary.get('execution_origin', 'unknown')
        origin_label = {'local_only': '仅本地', 'runtime_model': '程序模型',
                        'session_assisted': '会话证据', 'mixed': '混合', 'unknown': '未知'}.get(origin, origin)
        runtime = summary.get('runtime_evidence_summary', {})
        log += f"[result] 处理来源={origin_label}; 运行时段界={runtime.get('layout_breaks', 0)}; 运行时补入来源={runtime.get('added_sources', 0)}\n"
        findings = summary.get('review_summary', {})
        if findings:
            counts = findings.get('counts', {})
            log += (f"[提示] 原始={findings['raw_count']}；当前未决={findings['active_count']}；"
                    f"已由其他任务处理={counts.get('resolved_elsewhere', 0)}；"
                    f"重复提示={counts.get('duplicate_notice', 0)}；"
                    f"大模型回答被拒={counts.get('model_rejected', 0)}（包含在未决中）。提示数不等于错误数。\n")
            log += f"[报告] {summary.get('review_report', {}).get('markdown', '')}\n"
    elif exit_code != 0:
        markdown = epub = None
        log += '[result] status=failed; 本次未成功生成成品，请查看日志及运行记录。\n'
        if summary:
            log += f"[receipt] status={summary.get('status', 'unknown')}（记录可能来自先前尝试）\n"
    outputs = [p if p and Path(p).is_file() else None for p in (markdown, epub, report)]
    yield log, *outputs


def _format_ui_summary(log, epub, markdown, report):
    if log.startswith('[X] '):
        return f"❌ **参数检查未通过**\n\n{log[4:].strip()}"
    if '[result] status=failed' in log or ('[exit] ' in log and '[exit] 0' not in log):
        return '❌ **转换未成功**，请展开下方“运行详细日志”查看具体报错信息。'
    if '[exit] 0' not in log:
        for line in reversed(log.splitlines()):
            if line.startswith('[stage] '):
                return f'⏳ **正在处理中**：{line[8:].strip()}'
        return '⏳ **正在处理中**，请稍候…（首次解析 PDF 或调用大模型时可能需要数十秒至数分钟）'

    receipt = _read_json_dict(report) if report else None
    lines = []
    status = (receipt or {}).get('status')
    pending = len((receipt or {}).get('pending_review', [])) if receipt else None
    if pending == 0 or status == 'complete':
        lines.append('✅ **转换完成**')
    elif pending:
        lines.append(f'✅ **已生成电子书**（另有 {pending} 处需复核提示已记入转换报告，可按需人工核对）')
    else:
        lines.append('✅ **转换完成**')

    if report:
        lines.append(f'- 输出目录：`{Path(report).parent}`')
    if epub:
        lines.append(f'- EPUB 文件：`{Path(epub).name}`（已在下方提供下载）')
    elif markdown:
        lines.append(f'- Markdown 文件：`{Path(markdown).name}`（已在下方提供下载）')

    costs = (receipt or {}).get('costs') or {}
    parts = []
    if receipt and receipt.get('elapsed_seconds') is not None:
        total_secs = float(receipt['elapsed_seconds'])
        ingest_secs = costs.get('ingest_elapsed_seconds')
        if isinstance(ingest_secs, (int, float)) and not isinstance(ingest_secs, bool) and ingest_secs > 0:
            review_secs = max(0.0, total_secs - float(ingest_secs))
            parts.append(f'总耗时 {total_secs:.1f} 秒（其中 PDF 解析 {float(ingest_secs):.1f} 秒，整理与模型复核 {review_secs:.1f} 秒）')
        else:
            parts.append(f'耗时 {total_secs:.1f} 秒')
    if costs.get('model_calls') is not None:
        parts.append(f"模型请求 {costs['model_calls']} 次")
    if costs.get('known_tokens'):
        parts.append(f"词元消耗 {costs['known_tokens']}")
    if parts:
        lines.append('- 运行统计：' + '，'.join(parts))
    return '\n'.join(lines)


def _upload_outdir(pdf_upload):
    stem = Path(pdf_upload).stem or 'book'
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    return str((REPO / 'runs' / 'gui-outputs' / f'{stem}-{stamp}').resolve())


def run_ui_pipeline(pdf_upload, pdf_path, title, author, mode, cloud_provider,
                    cloud_base_url, cloud_api_key, cloud_model,
                    cloud_screen_enabled, cloud_screen_model, ollama_model,
                    parsed_folder, outdir, markdown_only, global_toc,
                    punctuation_normalize, max_workers, sample_pages,
                    screen_min_confidence, screen_max_candidates,
                    max_calls, output_token_budget, per_call_output_tokens,
                    *, config_path=None):
    """Gradio event handler translating friendly UI inputs into verified CLI runs."""
    target_config = Path(config_path) if config_path else LOCAL_CONFIG
    clean_pdf = _path(pdf_path) or _path(pdf_upload)
    clean_folder = _path(parsed_folder)
    if not clean_pdf and not clean_folder:
        yield '❌ **请先选择要转换的 PDF 文件**（或展开“高级选项”指定已有解析目录）。', '', None, None, None
        return

    clean_outdir = _path(outdir)
    if not clean_outdir and not clean_folder and _path(pdf_upload) and not _path(pdf_path):
        clean_outdir = _upload_outdir(clean_pdf)

    try:
        workers = _optional_int(max_workers, '并发处理数', minimum=1, maximum=8)
        calls = _optional_int(max_calls, '请求次数上限', minimum=1)
        budget = _optional_int(output_token_budget, '输出词元总预算', minimum=1)
        per_call = _optional_int(per_call_output_tokens, '单次输出上限', minimum=1)
        screen_cap = _optional_int(screen_max_candidates, '最大错字筛查候选数', minimum=0, maximum=1000)

        review_arg = mode
        review_config_arg = None
        model_arg = None
        text_screen_arg = None
        screen_model_arg = None

        if mode == 'offline':
            review_arg = 'offline'
            text_screen_arg = False
        elif mode == 'ollama':
            review_arg = 'ollama'
            model_arg = str(ollama_model or '').strip() or None
            text_screen_arg = False
        elif mode == 'cloud':
            selected_provider = cloud_provider if cloud_provider in ('openai_compat', 'nous') else 'openai_compat'
            existing = _read_json_dict(target_config) if target_config.is_file() else None
            existing_provider = (existing or {}).get('provider')
            if selected_provider == 'nous':
                ext = (existing or {}).get('external') if isinstance((existing or {}).get('external'), dict) else {}
                if existing_provider != 'nous' or ext.get('enabled') is not True:
                    save_cloud_config(
                        '',
                        '',
                        str(cloud_model or '').strip() or 'openai/gpt-6.2-sol',
                        screen_enabled=bool(cloud_screen_enabled),
                        screen_model=str(cloud_screen_model or '').strip() or 'openai/gpt-6-luna',
                        max_workers=workers or _SCREEN_WORKERS_DEFAULT,
                        max_calls=calls,
                        output_token_budget=budget,
                        per_call_output_tokens=per_call,
                        screen_max_candidates=screen_cap,
                        screen_min_confidence=screen_min_confidence,
                        global_toc=bool(global_toc),
                        cloud_provider='nous',
                        config_path=target_config,
                    )
                review_arg = 'nous'
            else:
                has_custom_endpoint = bool(str(cloud_base_url or '').strip() or str(cloud_api_key or '').strip())
                compat = (existing or {}).get('openai_compat') if isinstance((existing or {}).get('openai_compat'), dict) else {}
                if has_custom_endpoint or existing_provider != 'openai_compat' or compat.get('enabled', True) is not True:
                    save_cloud_config(
                        cloud_base_url,
                        cloud_api_key,
                        cloud_model,
                        screen_enabled=bool(cloud_screen_enabled),
                        screen_model=cloud_screen_model,
                        max_workers=workers or _SCREEN_WORKERS_DEFAULT,
                        max_calls=calls,
                        output_token_budget=budget,
                        per_call_output_tokens=per_call,
                        screen_max_candidates=screen_cap,
                        screen_min_confidence=screen_min_confidence,
                        global_toc=bool(global_toc),
                        cloud_provider='openai_compat',
                        config_path=target_config,
                    )
                review_arg = 'openai_compat'
            review_config_arg = str(target_config)
            model_arg = str(cloud_model or '').strip() or None
            text_screen_arg = bool(cloud_screen_enabled)
            screen_model_arg = str(cloud_screen_model or '').strip() or None
        else:
            raise ValueError('请选择有效的整理模式')
    except ValueError as exc:
        yield f'❌ **参数检查未通过**\n\n{exc}', f'[X] {exc}', None, None, None
        return

    for log, md_file, epub_file, report_file in run_pipeline(
        clean_folder,
        clean_pdf,
        title,
        author,
        clean_outdir,
        review_arg,
        calls,
        budget,
        None,
        sample_pages,
        engine='v060',
        model=model_arg,
        per_call_output_tokens=per_call,
        review_config=review_config_arg,
        text_screen=text_screen_arg,
        max_workers=workers,
        markdown_only=bool(markdown_only),
        global_toc=bool(global_toc),
        punctuation_normalize=bool(punctuation_normalize),
        screen_model=screen_model_arg,
        screen_max_candidates=screen_cap,
        screen_min_confidence=screen_min_confidence,
    ):
        yield _format_ui_summary(log, epub_file, md_file, report_file), log, epub_file, md_file, report_file


def _toggle_mode_panels(mode, cloud_provider):
    import gradio as gr
    c_ph, t_ph, p_ph = _budget_placeholders(mode, cloud_provider)
    return (
        gr.update(visible=(mode == 'cloud')),
        gr.update(visible=(mode == 'ollama')),
        gr.update(placeholder=c_ph),
        gr.update(placeholder=t_ph),
        gr.update(placeholder=p_ph),
    )


def _toggle_cloud_provider(cloud_provider, cur_model, cur_screen_model):
    import gradio as gr
    data = _read_json_dict(LOCAL_CONFIG) if LOCAL_CONFIG.is_file() else None
    c_ph, t_ph, p_ph = _budget_placeholders('cloud', cloud_provider)
    if cloud_provider == 'nous':
        ext = (data or {}).get('external') if isinstance((data or {}).get('external'), dict) else {}
        model_val = str(ext.get('model') or '').strip() or str(cur_model or '').strip() or 'openai/gpt-6.2-sol'
        scr = (data or {}).get('text_screen') if isinstance((data or {}).get('text_screen'), dict) else {}
        scr_val = (str(scr.get('model') or '').strip() if scr.get('provider') == 'nous' else '') or str(cur_screen_model or '').strip() or 'openai/gpt-6-luna'
        return (
            gr.update(visible=False),
            '复用本机 Hermes 登录凭据，无需填写接口地址与密钥；直接调整下方模型名称即可保存或开始转换。',
            model_val,
            scr_val,
            '',
            gr.update(placeholder=c_ph),
            gr.update(placeholder=t_ph),
            gr.update(placeholder=p_ph),
        )
    compat = (data or {}).get('openai_compat') if isinstance((data or {}).get('openai_compat'), dict) else {}
    model_val = str(compat.get('model') or '').strip()
    scr = (data or {}).get('text_screen') if isinstance((data or {}).get('text_screen'), dict) else {}
    scr_val = str(scr.get('model') or '').strip() if scr.get('provider') == 'openai_compat' else ''
    return (
        gr.update(visible=True),
        '填写 OpenAI 兼容接口地址、密钥和视觉模型即可启用云端处理；设置仅保存在本机。',
        model_val,
        scr_val,
        '',
        gr.update(placeholder=c_ph),
        gr.update(placeholder=t_ph),
        gr.update(placeholder=p_ph),
    )


def _handle_save_cloud(cloud_provider, base_url, api_key, model, screen_enabled, screen_model,
                       max_workers, max_calls, output_token_budget, per_call_output_tokens,
                       screen_max_candidates, screen_min_confidence, global_toc):
    try:
        message = save_cloud_config(
            base_url, api_key, model,
            screen_enabled=bool(screen_enabled),
            screen_model=screen_model,
            max_workers=max_workers,
            max_calls=max_calls,
            output_token_budget=output_token_budget,
            per_call_output_tokens=per_call_output_tokens,
            screen_max_candidates=screen_max_candidates,
            screen_min_confidence=screen_min_confidence,
            global_toc=bool(global_toc),
            cloud_provider=cloud_provider or 'openai_compat',
        )
        return message, ''
    except ValueError as exc:
        return f'❌ {exc}', api_key


def create_app():
    import gradio as gr

    defaults = load_local_cloud_defaults()
    key_placeholder = '已保存密钥，留空即可沿用；填写新密钥则会覆盖' if defaults['has_saved_key'] else 'sk-...'

    with gr.Blocks(title=f'pdf-to-epub v{__version__}') as app:
        gr.Markdown(
            f'# pdf-to-epub v{__version__}\n'
            '将扫描版中文 PDF 转换为排版清晰、适合电子书阅读器的 EPUB 与 Markdown。'
        )

        gr.Markdown('### 1. 选择书籍')
        pdf_upload = gr.File(label='选择或拖拽 PDF 文件', file_types=['.pdf'], type='filepath')
        with gr.Row():
            pdf_path = gr.Textbox(label='或直接输入本机 PDF 路径（可选，避免大文件复制）', placeholder=r'例如 D:\Books\book.pdf')
            title = gr.Textbox(label='书名（可选，留空自动取文件名）')
            author = gr.Textbox(label='作者（可选）')

        gr.Markdown('### 2. 选择整理模式')
        mode = gr.Radio(
            choices=[
                ('仅本地规则整理（免费、最快、无需大模型）', 'offline'),
                ('本机 Ollama 视觉复核（免费、需本机已启动 Ollama）', 'ollama'),
                ('云端视觉大模型（效果最佳，支持 OpenAI 兼容接口）', 'cloud'),
            ],
            value=defaults['default_mode'],
            label='处理方式',
        )

        with gr.Group(visible=(defaults['default_mode'] == 'cloud')) as cloud_group:
            cloud_provider = gr.Radio(
                choices=[
                    ('标准 OpenAI 兼容接口', 'openai_compat'),
                    ('本机 Hermes 认证通道', 'nous'),
                ],
                value=defaults['cloud_provider'],
                label='云端连接方式',
                visible=defaults['hermes_available'],
            )
            cloud_status = gr.Markdown(defaults['status_markdown'])
            with gr.Row(visible=(defaults['cloud_provider'] == 'openai_compat')) as compat_creds_row:
                cloud_base_url = gr.Textbox(
                    label='接口地址（Base URL）',
                    value=defaults['base_url'],
                    placeholder='https://api.openai.com/v1',
                )
                cloud_api_key = gr.Textbox(
                    label='接口密钥（API Key）',
                    type='password',
                    value='',
                    placeholder=key_placeholder,
                )
            with gr.Row():
                cloud_model = gr.Textbox(
                    label='视觉模型',
                    value=defaults['model'],
                    placeholder='例如 gpt-4o',
                )
                cloud_screen_model = gr.Textbox(
                    label='错字筛查模型（可选，推荐使用轻量快速文本模型）',
                    value=defaults['screen_model'],
                    placeholder='留空则与视觉模型相同',
                )
            with gr.Row():
                cloud_screen_enabled = gr.Checkbox(
                    label='开启全书错字与乱码筛查（原图盲读双重确认）',
                    value=defaults['screen_enabled'],
                )
                save_cloud_btn = gr.Button('保存云端设置', variant='secondary')
            cloud_save_status = gr.Markdown('')

        with gr.Group(visible=(defaults['default_mode'] == 'ollama')) as ollama_group:
            gr.Markdown('运行前请先在本机启动 Ollama 服务，并确认已拉取所选视觉模型。')
            ollama_model = gr.Textbox(label='Ollama 视觉模型', value=defaults['ollama_model'])

        with gr.Accordion('高级选项（一般无需修改）', open=False):
            with gr.Row():
                parsed_folder = gr.Textbox(
                    label='复用已有 MinerU 解析目录（可选，填写可跳过重复文字识别）',
                    placeholder=r'例如 D:\Books\parsed-book',
                )
                outdir = gr.Textbox(
                    label='自定义输出目录（可选）',
                    placeholder='留空则自动创建独立输出目录',
                )
            with gr.Row():
                markdown_only = gr.Checkbox(label='仅导出 Markdown（不生成 EPUB）', value=False)
                global_toc = gr.Checkbox(label='启用全书目录层级全局规划（云端模式）', value=True)
                punctuation_normalize = gr.Checkbox(label='规整中文正文半角标点', value=True)
            with gr.Row():
                max_workers = gr.Slider(minimum=1, maximum=8, step=1, value=defaults['max_workers'], label='并发处理数')
                sample_pages = gr.Slider(minimum=0, maximum=20, step=1, value=3, label='随机抽检页数')
            with gr.Row():
                screen_min_confidence = gr.Dropdown(
                    choices=[('仅高置信度（推荐）', 'high'), ('包含中等置信度', 'medium')],
                    value=defaults['screen_min_confidence'],
                    label='错字筛查严格度',
                )
                screen_max_candidates = gr.Textbox(
                    label='最大错字筛查候选数（可选）',
                    value=defaults['screen_max_candidates'],
                    placeholder='留空默认 200，填 0 不限',
                )
            with gr.Row():
                c_ph, t_ph, p_ph = defaults['budget_placeholders']
                max_calls = gr.Textbox(label='请求次数上限（可选）', value='', placeholder=c_ph)
                output_token_budget = gr.Textbox(label='输出词元总预算（可选）', value='', placeholder=t_ph)
                per_call_output_tokens = gr.Textbox(label='单次输出上限（可选）', value='', placeholder=p_ph)

        run_btn = gr.Button('开始转换', variant='primary', size='lg')
        summary_out = gr.Markdown('')
        with gr.Row():
            epub_out = gr.File(label='EPUB 电子书')
            md_out = gr.File(label='Markdown 文稿')
            report_out = gr.File(label='转换报告（JSON）')
        with gr.Accordion('运行详细日志', open=False):
            log_out = gr.Textbox(label='日志输出', lines=18, max_lines=36, interactive=False)

        mode.change(
            _toggle_mode_panels,
            [mode, cloud_provider],
            [cloud_group, ollama_group, max_calls, output_token_budget, per_call_output_tokens],
        )
        cloud_provider.change(
            _toggle_cloud_provider,
            [cloud_provider, cloud_model, cloud_screen_model],
            [compat_creds_row, cloud_status, cloud_model, cloud_screen_model, cloud_save_status, max_calls, output_token_budget, per_call_output_tokens],
        )
        save_cloud_btn.click(
            _handle_save_cloud,
            [
                cloud_provider, cloud_base_url, cloud_api_key, cloud_model, cloud_screen_enabled,
                cloud_screen_model, max_workers, max_calls, output_token_budget,
                per_call_output_tokens, screen_max_candidates, screen_min_confidence, global_toc,
            ],
            [cloud_save_status, cloud_api_key],
        )
        run_btn.click(
            run_ui_pipeline,
            [
                pdf_upload, pdf_path, title, author, mode, cloud_provider,
                cloud_base_url, cloud_api_key, cloud_model,
                cloud_screen_enabled, cloud_screen_model, ollama_model,
                parsed_folder, outdir, markdown_only, global_toc,
                punctuation_normalize, max_workers, sample_pages,
                screen_min_confidence, screen_max_candidates,
                max_calls, output_token_budget, per_call_output_tokens,
            ],
            [summary_out, log_out, epub_out, md_out, report_out],
        )
    return app


if __name__ == '__main__':
    import gradio as gr

    port = int(os.environ.get('GUI_PORT', '7861'))
    create_app().launch(
        server_name='127.0.0.1',
        server_port=port,
        inbrowser=os.environ.get('GUI_NO_BROWSER') != '1',
        show_error=True,
        css='.gradio-container {max-width: 960px; margin: auto}',
        theme=gr.themes.Soft(),
    )
