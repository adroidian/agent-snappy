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
            pictures = data.pop('images_jpeg', []) if fn.__module__ == 'print_vision' else []
            result = [json.dumps(data, allow_nan=False)]
            if pictures:
                import base64
                result.extend(Image(data=base64.b64decode(pic, validate=True), format='jpeg') for pic in pictures)
            if fn.__name__ in ('run_recipe', 'design_ornament', 'design_first_snow', 'render_model', 'make_repair_part', 'compose_plate', 'reprint_piece', 'prepare_replacement', 'slice_plate'):
                result.append(Image(path=data['preview']))
            return result
        except Exception as exc:
            raise ValueError(f'HOLD: {type(exc).__name__}. Check arguments and local job state; do not repeat a hardware request.') from None
    return wrapped


class SnappyServer(FastMCP):
    def __init__(self, name):
        super().__init__(name)
        self.strict_ops = {}

    async def call_tool(self, name, arguments):
        # Validate raw objects before SDK key dropping / JSON-string coercion.
        if name in self.strict_ops:
            from mcp.types import TextContent
            parts = self.strict_ops[name](**arguments)
            content = [TextContent(type='text', text=parts[0])]
            for picture in parts[1:]:
                content.append(picture.to_image_content())
            return content
        # FastMCP drops unknown keys before expose() can validate them.
        if name == 'estimate_material' and (set(arguments) - {'slices', 'currency'}
                                            or not isinstance(arguments.get('slices'), list)):
            raise ValueError('HOLD: expected slices and optional currency')
        if name == 'inspect_3mf' and set(arguments) != {'file'}:
            raise ValueError('HOLD: inspection accepts only file')
        if name == 'convert_3mf' and (set(arguments) - {'file', 'slots', 'plate'}
                                      or not isinstance(arguments.get('slots'), list)):
            raise ValueError('HOLD: expected file, slots and optional plate')
        return await super().call_tool(name, arguments)


def build_server(host_start=None, *, simulation=None):
    from print_history import OPERATIONS
    server = SnappyServer('Agent Snappy')
    for op in tools(host_start, simulation=simulation).values():
        wrapped = expose(op)
        server.add_tool(wrapped, structured_output=False)
        if op.__module__ in ('print_vision', 'native_plate') or op in OPERATIONS or op.__name__ in (
                                              'stage_print', 'preflight_print', 'start_print', 'slice_model',
                                              'get_materials', 'observe_print', 'simulate_print_control',
                                              'diagnose_stopped_print', 'make_repair_part', 'compose_plate', 'reprint_piece'):
            server.strict_ops[op.__name__] = wrapped
    return server


server = build_server()
if __name__ == '__main__':
    server.run(transport='stdio')
