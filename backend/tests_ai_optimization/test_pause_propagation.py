"""Guard against broad catch blocks silently completing a paused search."""
import ast
from pathlib import Path


def test_search_propagates_ai_control_and_persists_checkpoint_before_finish():
    path=Path(__file__).parents[1]/'app/services/auto_creative_search.py'
    module=ast.parse(path.read_text(encoding='utf8'))
    function=next(n for n in module.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='discover')
    handlers=[h for n in ast.walk(function) if isinstance(n,ast.Try) for h in n.handlers]
    assert any(any(isinstance(n,ast.Raise) for n in ast.walk(h)) and 'AIControlError' in ast.unparse(h) for h in handlers)
    assert 'metadataCheckpoint' in ast.unparse(function) and 'WAITING_AI' in ast.unparse(function)
