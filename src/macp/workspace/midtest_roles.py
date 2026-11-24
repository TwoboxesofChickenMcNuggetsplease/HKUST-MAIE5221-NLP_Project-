"""The three closed, ordered Mid Test course rosters."""

from typing import Literal, get_args

SoftwareRole = Literal["lead", "dev", "qa", "release"]
NewsroomRole = Literal["chief_editor", "reporter", "fact_checker", "editor"]
FundRole = Literal["fund_manager", "research", "risk", "marketing"]
Role = Literal[SoftwareRole, NewsroomRole, FundRole]
HistoryAuthor = Literal["user", Role]

ROLES: tuple[SoftwareRole, ...] = get_args(SoftwareRole)
NEWSROOM_ROLES: tuple[NewsroomRole, ...] = get_args(NewsroomRole)
FUND_ROLES: tuple[FundRole, ...] = get_args(FundRole)
COURSE_ROSTERS: tuple[tuple[Role, ...], ...] = (ROLES, NEWSROOM_ROLES, FUND_ROLES)
ALL_ROLES: tuple[Role, ...] = tuple(role for roster in COURSE_ROSTERS for role in roster)


def role_roster(role: str) -> tuple[Role, ...] | None:
    return next((roster for roster in COURSE_ROSTERS if role in roster), None)
