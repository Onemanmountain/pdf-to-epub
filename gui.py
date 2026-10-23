# -*- coding: utf-8 -*-
"""Gradio launcher for the local-first v0.5.0 CLI; offline review is default."""
import os
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parent
VENV_PY = Path(os.environ.get('MINERU_VENV', str(Path.home() / 'mineru-venv'))) / 'Scripts/python.exe'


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


def build_command(input_folder='', pdf='', title='', author='', outdir='', review='offline',
                  max_calls=0, output_token_budget=0, input_token_estimate_budget=None,
                  sample_pages=3, *, python=None):
    """Validate launch intent without importing an inference client or Gradio."""
    folder, pdf = _path(input_folder), _path(pdf)
    if not folder and not pdf:
        raise ValueError('请填写已有解析目录或原始 PDF 路径')
    if folder and not Path(folder).is_dir():
        raise ValueError('已有解析目录不存在')
    if pdf and not Path(pdf).is_file():
        raise ValueError('PDF 路径不存在')
    if review not in ('offline', 'nous'):
        raise ValueError('未知复核模式')
    calls = _integer(max_calls, '请求次数上限')
    tokens = _integer(output_token_budget, '输出 token 总预算')
    samples = _integer(sample_pages, '抽样页数')
    if review == 'nous' and (calls <= 0 or tokens <= 0):
        raise ValueError('外部复核需要明确设置正数请求次数和输出 token 总预算')
    source = Path(pdf or folder).resolve()
    title = str(title or '').strip() or (source.stem if pdf else source.name)
    output_source = Path(folder).resolve() if folder else source
    output_name = output_source.name + '-v050' if folder else source.stem + '-v050'
    output = Path(_path(outdir)).resolve() if _path(outdir) else output_source.with_name(output_name)
    if folder and (output == output_source or output_source in output.parents or output in output_source.parents):
        raise ValueError('输出目录必须与原始解析目录分开，不能互相包含')
    executable = python or (str(VENV_PY) if VENV_PY.is_file() else sys.executable)
    cmd = [executable, '-m', 'engine.v050', '--outdir', str(output), '--title', title,
           '--author', str(author or ''), '--review', review, '--sample-pages', str(samples)]
    if folder:
        cmd += ['--input', str(Path(folder).resolve())]
    if pdf:
        cmd += ['--pdf', str(Path(pdf).resolve())]
    if review == 'nous':
        cmd += ['--max-calls', str(calls), '--output-token-budget', str(tokens)]
        if input_token_estimate_budget not in (None, ''):
            estimate = _integer(input_token_estimate_budget, '输入 token 估算预算', minimum=1)
            cmd += ['--input-token-estimate-budget', str(estimate)]
    return cmd


def run_pipeline(input_folder, pdf, title, author, outdir, review, max_calls,
                 output_token_budget, input_token_estimate_budget, sample_pages):
    try:
        cmd = build_command(input_folder, pdf, title, author, outdir, review, max_calls,
                            output_token_budget, input_token_estimate_budget, sample_pages)
    except ValueError as exc:
        yield '[X] ' + str(exc), None, None, None
        return
    log = '$ ' + subprocess.list2cmdline(cmd) + '\n'
    yield log, None, None, None
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
    env.pop('PYTHONPATH', None)
    markdown = epub = report = None
    try:
        with subprocess.Popen(cmd, cwd=REPO, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace') as proc:
            for line in proc.stdout:
                log += line
                if line.startswith('[done] Markdown -> '):
                    markdown = line.split('->', 1)[1].strip()
                elif line.startswith('[done] EPUB -> '):
                    epub = line.split('->', 1)[1].strip()
                elif line.startswith('转换报告 -> '):
                    report = line.split('->', 1)[1].strip()
                yield log, None, None, None
            proc.wait()
            log += f'\n[exit] {proc.returncode}\n'
    except OSError as exc:
        log += '[X] 无法启动转换：' + str(exc) + '\n'
    outputs = [p if p and Path(p).is_file() else None for p in (markdown, epub, report)]
    yield log, *outputs


def create_app():
    import gradio as gr

    with gr.Blocks(title='pdf-to-epub v0.5.0') as app:
        gr.Markdown('# pdf-to-epub v0.5.0\nMinerU 初稿 → 本地整理 → 按预算定向复核 → EPUB。'
                    '\n\n默认仅做本地整理，不调用外部复核模型。已有解析可直接复用；仅提供 PDF 时先运行本地 MinerU，耗时和显存另计。')
        with gr.Row():
            parsed = gr.Textbox(label='已有解析目录（推荐复用）', placeholder=r'D:\Books\parsed-book')
            pdf = gr.Textbox(label='原始 PDF（新解析或补充原图路径）', placeholder=r'D:\Books\book.pdf')
        with gr.Row():
            title = gr.Textbox(label='书名（留空取文件/目录名）')
            author = gr.Textbox(label='作者')
        outdir = gr.Textbox(label='独立输出目录（留空在输入旁创建同名 -v050 目录）')
        with gr.Accordion('定向复核与预算', open=False):
            review = gr.Dropdown(choices=[('本地整理，暂不调用外部模型', 'offline'), ('Nous 外部定向复核', 'nous')],
                                 value='offline', label='复核模式')
            with gr.Row():
                calls = gr.Number(value=0, precision=0, label='请求次数上限（外部模式必填）')
                output_tokens = gr.Number(value=0, precision=0, label='输出 token 总预算（外部模式必填）')
            with gr.Row():
                input_tokens = gr.Number(value=None, precision=0, label='输入 token 估算预算（可选，非费用硬上限）')
                samples = gr.Number(value=3, precision=0, label='未报警页抽样数（离线只登记待复核）')
            gr.Markdown('外部复核默认每次预留 2,048 个输出 token；总预算小于该值时不会发起请求。'
                        '原始页面图像会发送给选定服务。复核未完成或预算耗尽时保留原文并写入报告。')
        gr.Markdown('输出可能为 `complete_with_review_pending`：已生成电子书仍有待复核项。'
                    '封装检查通过不代表全文逐字核验；请查看转换报告。')
        run_btn = gr.Button('开始转换', variant='primary')
        log_out = gr.Textbox(label='运行日志', lines=22, max_lines=40, interactive=False)
        with gr.Row():
            md_out = gr.File(label='Markdown')
            epub_out = gr.File(label='EPUB')
            report_out = gr.File(label='转换报告 job.json')
        run_btn.click(run_pipeline, [parsed, pdf, title, author, outdir, review, calls,
                                    output_tokens, input_tokens, samples],
                      [log_out, md_out, epub_out, report_out])
    return app


if __name__ == '__main__':
    import gradio as gr
    create_app().launch(server_name='127.0.0.1', server_port=7861,
                        inbrowser=os.environ.get('GUI_NO_BROWSER') != '1', show_error=True,
                        css='.gradio-container {max-width: 960px; margin: auto}', theme=gr.themes.Soft())
