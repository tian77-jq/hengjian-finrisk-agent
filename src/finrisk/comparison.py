"""Source-bound instant comparison metadata; no values or inferred field suffixes."""
from dataclasses import dataclass
from datetime import date
from .errors import InvalidInput

@dataclass(frozen=True, slots=True)
class ComparisonBasis:
    current_at: date
    base_at: date
    current_header: str
    base_header: str
    change_header: str
    current_column: int
    base_column: int
    change_column: int
    kind: str = 'change_since_base'

    def __post_init__(self):
        if self.base_at >= self.current_at or self.kind != 'change_since_base':
            raise InvalidInput('比较基期必须早于当前观察时点')
        if not all((self.current_header, self.base_header, self.change_header)):
            raise InvalidInput('比较关系必须保存三列原始表头')
        if len({self.current_column,self.base_column,self.change_column}) != 3:
            raise InvalidInput('比较列位置不能重叠')

    def as_dict(self):
        return {'current_period':self.current_at.isoformat(),
                'comparison_base':self.base_at.isoformat(),'comparison_kind':self.kind,
                'current_header':self.current_header,'base_header':self.base_header,
                'change_header':self.change_header,'current_column':self.current_column,
                'base_column':self.base_column,'change_column':self.change_column}

    @classmethod
    def from_dict(cls,x):
        return cls(date.fromisoformat(x['current_period']),date.fromisoformat(x['comparison_base']),
                   x['current_header'],x['base_header'],x['change_header'],
                   x['current_column'],x['base_column'],x['change_column'],x['comparison_kind'])
