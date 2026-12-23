"""Agent Snappy local stdio interface. The host, never a prompt, grants capabilities."""
import functools
import json
from mcp.server.fastmcp import FastMCP, Image
from pydantic import ConfigDict, validate_call
from fabrication import tools


def expose(fn):
    checked = validate_call(config=ConfigDict(strict=True))(fn)

    @functools.wraps(fn)
    def wrapped(**args):
        try:
            data = checked(**args)
            result = [json.dumps(data, allow_nan=False)]
            if fn.__name__ in ('run_recipe', 'design_first_snow', 'render_model'):
                result.append(Image(path=data['preview']))
            return result
        except Exception as exc:
            raise ValueError(f'HOLD: {type(exc).__name__}. Check arguments and local job state; do not repeat a hardware request.') from None
    return wrapped


def build_server(host_start=None):
    server = FastMCP('Agent Snappy')
    for op in tools(host_start).values():
        server.add_tool(expose(op), structured_output=False)
    return server


server = build_server()
if __name__ == '__main__':
    server.run(transport='stdio')
