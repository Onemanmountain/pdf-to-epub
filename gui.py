# -*- coding: utf-8 -*-
"""Gradio launcher for daily v060; external review requires explicit budgets."""
import json
import os
from pathlib import Path
import subprocess
import sys
from engine.v060 import __version__
from engine.v060.review_config import resolve_review

REPO = Path(__file__).resolve().parent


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
        raise ValueError(name + f'必须是 ≥ {minimum} 的整数') from None
    return number


def build_command(input_folder='', pdf='', title='', author='', outdir='', review=None,
                  max_calls=None, output_token_budget=None, input_token_estimate_budget=None,
                  sample_pages=3, *, python=None, engine='v060', model=None,
                  per_call_output_tokens=None, review_config=None, text_screen=None, max_workers=None):
    """Validate launch intent without importing an inference client or Gradio."""
    folder, pdf = _path(input_folder), _path(pdf)
    if not folder and not pdf:
        raise ValueError('请填写已有解析目录或原始 PDF 路径')
    if folder and not Path(folder).is_dir():
        raise ValueError('已有解析目录不存在')
    if pdf and not Path(pdf).is_file():
        raise ValueError('PDF 路径不存在')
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
    workers = None if max_workers in (None, '') else _integer(max_workers, '并发工作数', minimum=1)
    if workers is not None and workers > 8:
        raise ValueError('并发工作数必须是 1-8 的整数')
    samples = _integer(sample_pages, '抽样页数')
    # Convert Gradio integral floats before applying the same file gate as the CLI.
    calls = None if max_calls in (None, '') else _integer(max_calls, '请求次数上限')
    tokens = None if output_token_budget in (None, '') else _integer(output_token_budget, '输出 token 总预算')
    per_call = None if per_call_output_tokens in (None, '') else _integer(per_call_output_tokens, '单次输出 token 上限', minimum=1)
    estimate = None if input_token_estimate_budget in (None, '') else _integer(input_token_estimate_budget, '输入 token 估算预算')
    settings = resolve_review(_path(review_config) or None,
        review=review if review not in ('', 'config') else None,
        model=str(model).strip() if model else None, max_calls=calls, output_token_budget=tokens,
        input_token_estimate_budget=estimate, per_call_output_tokens=per_call,
        text_screen=screen_flag if engine == 'v060' else None)
    review = settings['provider']
    if engine == 'v050' and review != 'offline':
        raise ValueError('v050 兼容入口请显式选择 offline；日常模型复核使用 v060')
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
    if review_config and engine == 'v060':
        cmd += ['--review-config', str(Path(_path(review_config)).resolve())]
    if engine == 'v060':
        if screen_flag is True:
            cmd.append('--text-screen')
        elif screen_flag is False:
            cmd.append('--no-text-screen')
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
                 text_screen='config', max_workers=None):
    try:
        cmd = build_command(input_folder, pdf, title, author, outdir, review, max_calls,
                            output_token_budget, input_token_estimate_budget, sample_pages,
                            engine=engine, model=model, per_call_output_tokens=per_call_output_tokens,
                            review_config=review_config, text_screen=text_screen, max_workers=max_workers)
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


def create_app():
    import gradio as gr

    with gr.Blocks(title=f"pdf-to-epub v{__version__}") as app:
        gr.Markdown(f'# pdf-to-epub v{__version__}\nMinerU 初稿 → 确定性版面整理 → 目录层级规划 → 定向视觉复核 → EPUB。'
                    '\n\n默认连接本机 Ollama（`qwen2.5vl:7b`）；服务或模型缺失时明确报错，不自动下载。'
                    '云端复核（标准 OpenAI 兼容接口 `openai_compat` 或开发期 `nous`）须通过配置文件明确启用。仅提供 PDF 时先运行本地 MinerU。')
        with gr.Row():
            parsed = gr.Textbox(label='已有解析目录（推荐复用）', placeholder=r'D:\Books\parsed-book')
            pdf = gr.Textbox(label='原始 PDF（新解析或补充原图路径）', placeholder=r'D:\Books\book.pdf')
        with gr.Row():
            title = gr.Textbox(label='书名（留空取文件/目录名）')
            author = gr.Textbox(label='作者')
        outdir = gr.Textbox(label='独立输出目录（留空在输入旁创建同名 -v060 目录）')
        with gr.Accordion('定向复核、文本筛查与预算', open=False):
            review = gr.Dropdown(choices=[('按配置文件（默认本地 Qwen）', 'config'), ('本地 Ollama 复核', 'ollama'),
                                         ('OpenAI 兼容接口（需配置启用）', 'openai_compat'), ('仅本地整理，跳过模型', 'offline')],
                                 value='config', label='复核模式')
            review_config = gr.Textbox(value='', label='复核配置文件（留空使用仓库 review_config.json）')
            with gr.Row():
                calls = gr.Number(value=None, precision=0, label='请求次数上限（留空用配置）')
                output_tokens = gr.Number(value=None, precision=0, label='输出 token 总预算（留空用配置）')
            with gr.Row():
                input_tokens = gr.Number(value=None, precision=0, label='输入 token 估算预算（可选，非费用硬上限）')
                samples = gr.Number(value=3, precision=0, label='未报警页抽样数（离线只登记待复核）')
            with gr.Row():
                text_screen = gr.Dropdown(choices=[('按配置文件', 'config'), ('开启文本筛查', 'on'), ('关闭文本筛查', 'off')],
                                          value='config', label='全书文本异常筛查（需云端视觉确认）')
                max_workers = gr.Number(value=None, precision=0, label='并发工作数（1-8，留空用配置）')
            model = gr.Textbox(value='', label='模型名称（留空用配置）')
            per_call = gr.Number(value=None, precision=0, label='单次输出 token 上限（留空用配置）')
            gr.Markdown('复核预算与服务参数来自配置文件；外部凭证须写入私有配置文件或环境变量，界面参数不能绕过配置启用外部服务。')
        with gr.Accordion('兼容入口', open=False):
            engine = gr.Dropdown(choices=['v060', 'v050'], value='v060', label='引擎版本（v050 显式回退）')
        gr.Markdown('输出可能为 `complete_with_review_pending`：已生成电子书仍有待复核项。'
                    '封装检查通过不代表全文逐字核验；请查看转换报告。')
        run_btn = gr.Button('开始转换', variant='primary')
        log_out = gr.Textbox(label='运行日志', lines=22, max_lines=40, interactive=False)
        with gr.Row():
            md_out = gr.File(label='Markdown')
            epub_out = gr.File(label='EPUB')
            report_out = gr.File(label='转换报告 job.json')
        run_btn.click(run_pipeline, [parsed, pdf, title, author, outdir, review, calls,
                                    output_tokens, input_tokens, samples, engine, model, per_call, review_config,
                                    text_screen, max_workers],
                      [log_out, md_out, epub_out, report_out])
    return app


if __name__ == '__main__':
    import gradio as gr
    create_app().launch(server_name='127.0.0.1', server_port=7861,
                        inbrowser=os.environ.get('GUI_NO_BROWSER') != '1', show_error=True,
                        css='.gradio-container {max-width: 960px; margin: auto}', theme=gr.themes.Soft())
