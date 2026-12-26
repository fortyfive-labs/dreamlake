"""``dreamlake.dash``: the ``dreamlake_dash`` package under the DreamLake name.

This file ships in the ``dreamlake-dash`` wheel. That wheel must never contain
``dreamlake/__init__.py``: the ``dreamlake`` package owns it. Without that
package installed, ``dreamlake`` is a plain namespace folder.
"""
import sys
from importlib import import_module
from importlib.abc import Loader, MetaPathFinder
from importlib.util import find_spec, spec_from_loader

import dreamlake_dash

# For type checkers and editors; at run time this module is replaced below.
from dreamlake_dash import *  # noqa: F401,F403

_ALIAS = __name__ + "."
_REAL = dreamlake_dash.__name__ + "."


class _SubmoduleAlias(MetaPathFinder, Loader):
    """Import ``dreamlake.dash.x`` as the one module ``dreamlake_dash.x``.

    Without this, Python would load the same file a second time and create
    second copies of its classes.
    """

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(_ALIAS):
            return None
        real = find_spec(_REAL + fullname[len(_ALIAS):])
        if real is None:
            return None
        return spec_from_loader(fullname, self, origin=real.origin)

    def exec_module(self, module):
        name = module.__spec__.name
        sys.modules[name] = import_module(_REAL + name[len(_ALIAS):])


sys.meta_path.insert(0, _SubmoduleAlias())

# Register what is already loaded. A later import would also set the submodule
# as an attribute of the package, and `experiment` is both a submodule and the
# public decorator, so the decorator would be lost.
for _name, _module in list(sys.modules.items()):
    if _name.startswith(_REAL):
        sys.modules[_ALIAS + _name[len(_REAL):]] = _module

sys.modules[__name__] = dreamlake_dash
