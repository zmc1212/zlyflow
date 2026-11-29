from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import routes_library, routes_publish, routes_settings, routes_tasks
from .library import Library
from .runner import WorkflowRunner
from ..api_errors import call_core


def register(app, engine):
    library = Library(engine.data_dir)
    runner = WorkflowRunner(library)
    app.state.drama_library = library
    app.state.drama_runner = runner
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original_lifespan(application):
            runner.start_scheduler()
            try:
                yield
            finally:
                runner.stop_scheduler()

    app.router.lifespan_context = lifespan
    active = engine.has_active_work
    engine.has_active_work = lambda: active() or runner.has_active_work()
    api = APIRouter(prefix='/api/drama')

    @app.middleware('http')
    async def local_origin(request: Request, call_next):
        origin = request.headers.get('origin')
        if request.url.path.startswith('/api/') and origin:
            parsed = urlsplit(origin)
            if parsed.hostname not in {'127.0.0.1', 'localhost'} or parsed.netloc != request.headers.get('host'):
                return JSONResponse({'detail': '本机接口拒绝跨站请求'}, status_code=403)
        if request.headers.get('host', '').split(':')[0] not in {'127.0.0.1', 'localhost'}:
            return JSONResponse({'detail': '仅允许本机访问'}, status_code=403)
        return await call_next(request)

    def call(fn, *args):
        return call_core(fn, args)

    # 四个资源域各持一份注册函数；路由体逐字位于各自模块，行为与拆分前一致。
    context = SimpleNamespace(library=library, runner=runner, call=call, engine=engine)
    routes_library.register(api, context)
    routes_tasks.register(api, context)
    routes_publish.register(api, context)
    routes_settings.register(api, context)
    app.include_router(api)
