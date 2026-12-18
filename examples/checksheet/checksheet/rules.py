from obox.query import Predicate, Today

ALL_OK = Predicate({"items": {"some": {}, "every": {"status": "OK"}}})
OVERDUE = Predicate({"planned_date": {"lt": Today()}, "check_date": None})
DUE_TODAY = Predicate({"planned_date": Today(), "check_date": None})
PENDING = Predicate({"check_date": {"not": None}, "approved_at": None})
APPROVED = Predicate({"approved_at": {"not": None}})
APPROVABLE = PENDING & Predicate({"items": {"some": {}, "every": {"status": {"not": None}}}})
