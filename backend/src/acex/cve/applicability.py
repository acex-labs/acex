"""Whether the inventory runs what a CVE describes.

NVD describes a CVE's vulnerable setups as configurations of CPE criteria. Each platform in the inventory - a vendor,
OS, version and hardware model that some asset has - is matched against them, and every answer is True, False or None
for cannot tell: an asset whose version is not known yet, a version NVD writes in a way the OS's scheme can't read.
Answers combine in three-valued logic, so a single None never turns a False into a True.

Hardware criteria are matched by model name, ignoring case and punctuation. A model NVD lists under another name is
not matched: an AND configuration that names the hardware it runs on then does not apply to the asset.

What a CVE's content means for a platform is kept by the hashes of both, so a CVE is matched again only when NVD
changes it and an asset only when it comes to run another platform.
"""

import hashlib
import operator
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from acex.cve.store import CveStore
from acex.models import Asset, AssetCluster, AssetClusterLink, LogicalNode, Node
from acex.models.cve import Cve, CveCpeMatch, CveMatch, CvePlatform, CveSyncState
from acex_devkit.models.cpe import Cpe, CpeConfiguration, CpeMatch, CpeNode, PlatformCpe
from acex_devkit.models.cve import CveAffectedAsset, CveApplicability, CveTarget
from acex_devkit.models.node_response import AssetRefType
from acex_devkit.models.os_version import OsVersionScheme
from acex_devkit.models.platform import OS
from sqlalchemy import delete, or_, update
from sqlmodel import select


@dataclass(frozen=True, slots=True)
class Platform:
    """What an asset is, as far as a CVE is concerned."""

    vendor: str
    os: str
    os_version: str | None
    hardware_model: str


@dataclass(frozen=True, slots=True)
class InventoryAsset:
    """An asset of a node."""

    asset_id: int
    vendor: str
    os: str
    os_version: str | None
    hardware_model: str
    platform_hash: str
    node_id: int
    hostname: str | None
    site: str | None

    @property
    def platform(self) -> Platform:
        return Platform(str(self.vendor), str(self.os), self.os_version, self.hardware_model)


class CveInventory:
    """The assets of every node, and the platform products CVEs are fetched for. An asset no node has is not counted:
    nothing runs on it."""

    def __init__(self, db):
        self.db = db

    def read(self) -> list[InventoryAsset]:
        """A node's own asset, and each member of a node's cluster, read in two queries."""
        columns = (
            Asset.id,
            Asset.vendor,
            Asset.os,
            Asset.os_version,
            Asset.hardware_model,
            Asset.platform_hash,
            Node.id,
            LogicalNode.hostname,
            LogicalNode.site,
        )
        own = (
            select(*columns)
            .select_from(Node)
            .join(LogicalNode, LogicalNode.id == Node.logical_node_id)
            .join(Asset, Asset.id == Node.asset_ref_id)
            .where(Node.asset_ref_type == AssetRefType.asset)
        )
        members = (
            select(*columns)
            .select_from(Node)
            .join(LogicalNode, LogicalNode.id == Node.logical_node_id)
            .join(AssetCluster, AssetCluster.id == Node.asset_ref_id)
            .join(AssetClusterLink, AssetClusterLink.cluster_id == AssetCluster.id)
            .join(Asset, Asset.id == AssetClusterLink.asset_id)
            .where(Node.asset_ref_type == AssetRefType.asset_cluster)
        )
        session = next(self.db.get_session())
        try:
            rows = [row for query in (own, members) for row in session.execute(query).all()]
        finally:
            session.close()
        # An asset written without the ORM has no hash: it is hashed as the ORM would.
        return [InventoryAsset(*row[:5], row[5] or Asset.platform_digest(*row[1:5]), *row[6:]) for row in rows]

    def targets(self, assets: list[InventoryAsset] | None = None) -> list[CveTarget]:
        """The CPE product of every OS the inventory runs, with the versions and models of it."""
        targets: dict[str, CveTarget] = {}
        for asset in self.read() if assets is None else assets:
            cpe = PlatformCpe.os_cpe(asset.vendor, asset.os, asset.hardware_model)
            if cpe is None:
                continue
            target = targets.setdefault(
                cpe.match_string, CveTarget(cpe=cpe.match_string, vendor=str(asset.vendor), os=str(asset.os))
            )
            target.assets += 1
            if asset.os_version and asset.os_version not in target.os_versions:
                target.os_versions.append(asset.os_version)
            if asset.hardware_model not in target.hardware_models:
                target.hardware_models.append(asset.hardware_model)
        for target in targets.values():
            target.os_versions.sort()
            target.hardware_models.sort()
        return sorted(targets.values(), key=lambda t: t.cpe)


class PlatformMatcher:
    """Whether one platform is what a CVE's criteria name."""

    NOT_ALNUM = re.compile(r"[^0-9a-z]")
    RELEASE = re.compile(r"\d+(?:\.\d+){0,2}")
    #: Words NVD writes for "every version" and "no version".
    ANY = ("*", "-", "")
    BOUNDS = (
        ("version_start_including", operator.ge),
        ("version_start_excluding", operator.gt),
        ("version_end_including", operator.le),
        ("version_end_excluding", operator.lt),
    )

    def __init__(self, platform: Platform, cpes: dict[str, Cpe]):
        self.platform = platform
        self.cpes = cpes
        self.os_cpe = PlatformCpe.os_cpe(platform.vendor, platform.os, platform.hardware_model)
        self.vendor = PlatformCpe.vendor(platform.vendor)
        self.model = self.folded(platform.hardware_model)
        self.scheme = OsVersionScheme.for_os(OS(platform.os))
        self.version = self.version_key(platform.os_version) if platform.os_version else None

    # --- a CVE ----------------------------------------------------------
    def result(self, configurations: list[CpeConfiguration]) -> bool | None:
        """Whether the platform is in a vulnerable configuration. A CVE NVD has not analysed has none: cannot tell."""
        if not configurations:
            return None
        return self.any_of(self.configuration(c) for c in configurations)

    def named(self, configurations: list[CpeConfiguration]) -> bool:
        """Whether any criterion names the platform's OS product or its hardware, whatever the version."""
        return any(self.names(self.cpe(m.criteria)) for c in configurations for n in c.nodes for m in n.matches)

    def configuration(self, configuration: CpeConfiguration) -> bool | None:
        """An AND configuration is a product running on a platform: every node counts, those that only name the
        platform too. In an OR configuration only the vulnerable criteria do."""
        if not configuration.nodes:
            return False
        if configuration.operator == "AND":
            result = self.all_of(self.node(n, vulnerable_only=False) for n in configuration.nodes)
        else:
            result = self.any_of(self.node(n, vulnerable_only=True) for n in configuration.nodes)
        return self.negated(result, configuration.negate)

    def node(self, node: CpeNode, vulnerable_only: bool) -> bool | None:
        matches = [m for m in node.matches if m.vulnerable or not vulnerable_only]
        if not matches:
            return False
        results = (self.match(m) for m in matches)
        return self.negated(self.all_of(results) if node.operator == "AND" else self.any_of(results), node.negate)

    def match(self, match: CpeMatch) -> bool | None:
        cpe = self.cpe(match.criteria)
        if cpe.part == "h":
            return self.names(cpe)
        if not self.names(cpe):
            return False
        ranged = [(getattr(match, name), compare) for name, compare in self.BOUNDS if getattr(match, name)]
        if cpe.version in self.ANY and not ranged:
            return True
        if self.platform.os_version is None:
            return None
        if cpe.version not in self.ANY:
            return self.same_version(cpe)
        return self.in_range(ranged)

    def names(self, cpe: Cpe) -> bool:
        if cpe.part == "h":
            return cpe.vendor == self.vendor and self.folded(cpe.product) == self.model
        return self.os_cpe is not None and (cpe.vendor, cpe.product) == (self.os_cpe.vendor, self.os_cpe.product)

    # --- versions -------------------------------------------------------
    def same_version(self, cpe: Cpe) -> bool:
        """The platform's version is the one named. NVD writes some releases in two fields (Junos ``22.4`` and
        ``r1-s2``), and a version it gives with any update (``22.4``, ``*``) is every release of it. A build NVD
        leaves out is any build."""
        named = cpe.version if cpe.update in self.ANY else cpe.version + cpe.update
        theirs = self.version_key(named)
        if theirs is not None and self.version is not None:
            return self.version[:4] == theirs[:4] and theirs[4] in (None, self.version[4])
        ours, named = self.platform.os_version.casefold(), named.casefold()
        if ours == named:
            return True
        return cpe.update == "*" and ours.startswith(named) and not ours[len(named) : len(named) + 1].isdigit()

    def in_range(self, ranged: list) -> bool | None:
        if self.version is None:
            return None
        ours = self.ordered(self.version)
        for bound, compare in ranged:
            key = self.version_key(bound)
            if key is not None:
                within = compare(ours, self.ordered(key))
            else:
                release = self.release(bound)
                if release is None:
                    return None
                within = compare(ours[: len(release)], release)
            if not within:
                return False
        return True

    def release(self, bound: str) -> tuple[int, ...] | None:
        """A bound NVD gives as a release train rather than a version the scheme reads, Junos ``23.1`` for every
        23.1R release: its numbers, compared with as many of ours. None if it is not one."""
        match = self.RELEASE.fullmatch(bound.strip())
        return tuple(int(n) for n in match.group(0).split(".")) if match else None

    def version_key(self, raw: str) -> tuple | None:
        """The version in comparable form as the OS's scheme reads it, the build kept apart; None if it can't. NVD
        writes versions in lower case, which some schemes only read in upper case."""
        if self.scheme is None:
            return None
        for text in (raw, raw.upper()):
            if self.scheme.accepts(text):
                version = self.scheme.normalize(text)
                if version is not None:
                    qualifier = (version.qualifier or "").casefold()
                    return (version.major, version.minor, version.patch or 0, qualifier, version.build)
        return None

    @staticmethod
    def ordered(key: tuple) -> tuple:
        return (*key[:4], key[4] or 0)

    # --- helpers --------------------------------------------------------
    def cpe(self, criteria: str) -> Cpe:
        """A criterion's CPE name, read once for every platform."""
        if criteria not in self.cpes:
            self.cpes[criteria] = Cpe.parse(criteria)
        return self.cpes[criteria]

    @classmethod
    def folded(cls, text: str) -> str:
        return cls.NOT_ALNUM.sub("", text.casefold())

    @staticmethod
    def negated(result: bool | None, negate: bool) -> bool | None:
        return (not result) if negate and result is not None else result

    @staticmethod
    def any_of(results) -> bool | None:
        results = list(results)
        if True in results:
            return True
        return None if None in results else False

    @staticmethod
    def all_of(results) -> bool | None:
        results = list(results)
        if False in results:
            return False
        return None if None in results else True


class Applicability:
    """A CVE's applicability to the inventory, from what its content was matched to on each platform."""

    RANK = {CveApplicability.affected: 0, CveApplicability.unknown: 1, CveApplicability.not_applicable: 2}

    def __init__(self, assets: list[InventoryAsset]):
        self.assets = assets
        self.platforms = Counter(a.platform_hash for a in assets)
        #: The nodes running each platform; a cluster's node once, whichever of its members run it.
        self.nodes: dict[str, set[int]] = defaultdict(set)
        for asset in assets:
            self.nodes[asset.platform_hash].add(asset.node_id)

    @property
    def fingerprint(self) -> str:
        """Changes when an asset is added, removed or changes platform, or the matching changes: what applicability
        and the count of affected assets are worked out from."""
        assets = sorted(f"{a.asset_id} {a.platform_hash}" for a in self.assets)
        text = "\n".join([f"matching {CveMatches.MATCHING}", *assets])
        return hashlib.sha256(text.encode()).hexdigest()

    def evaluate(self, verdicts: dict[str, CveApplicability], configured: bool) -> tuple[CveApplicability, int]:
        """The CVE's applicability, and how many assets it affects. `verdicts` are by platform hash, for the
        platforms the CVE names; a CVE NVD has not given configurations cannot be told."""
        affected = sum(self.platforms[p] for p, v in verdicts.items() if v == CveApplicability.affected)
        if affected:
            return CveApplicability.affected, affected
        if not configured or any(self.platforms[p] for p, v in verdicts.items() if v == CveApplicability.unknown):
            return CveApplicability.unknown, 0
        return CveApplicability.not_applicable, 0

    def assets_of(self, verdicts: dict[str, CveApplicability]) -> list[CveAffectedAsset]:
        """Every asset whose platform the CVE names, each with its own applicability: affected first."""
        rows = [
            CveAffectedAsset(
                asset_id=a.asset_id,
                node_id=a.node_id,
                hostname=a.hostname,
                site=a.site,
                vendor=str(a.vendor),
                os=str(a.os),
                os_version=a.os_version,
                hardware_model=a.hardware_model,
                applicability=verdicts[a.platform_hash],
            )
            for a in self.assets
            if a.platform_hash in verdicts
        ]
        return sorted(rows, key=lambda r: (self.RANK[r.applicability], (r.hostname or "").casefold(), r.asset_id))


class CveMatches:
    """Which platforms each CVE's content affects, kept in `cve_match` by the hash of the content and the hash of the
    platform. Only what is new is matched: a CVE whose content changed against the platforms already matched, and a
    platform the inventory has come to run against every CVE. A platform the inventory no longer runs is forgotten."""

    #: Raise when the matching changes, so that every CVE is matched again with it.
    MATCHING = 2
    BATCH = 500

    def __init__(self, store: CveStore):
        self.store = store

    def lock(self, session, wait: bool) -> bool:
        """Take the right to bring the matches up to date, held until the session commits: one session at a time.
        Without `wait`, False when another session holds it, which is then doing the work."""
        if session.get(CveSyncState, "matching") is None:
            session.add(CveSyncState(key="matching", value="0"))
            session.flush()
        query = select(CveSyncState).where(CveSyncState.key == "matching")
        return session.exec(query.with_for_update(skip_locked=not wait)).first() is not None

    def refresh(self, session, assets: list[InventoryAsset]) -> set[int]:
        """Bring the matches up to date with the CVEs and the inventory; the CVEs whose content was matched anew."""
        stored = session.get(CveSyncState, "matching")
        if stored is None or stored.value != str(self.MATCHING):
            session.exec(delete(CveMatch))
            session.exec(delete(CvePlatform))
            session.exec(update(Cve).values(matched_hash=None))
            session.merge(CveSyncState(key="matching", value=str(self.MATCHING)))
        platforms = {a.platform_hash: a.platform for a in assets}
        known = set(session.exec(select(CvePlatform.platform_hash)).all())
        gone = list(known - platforms.keys())
        session.exec(delete(CveMatch).where(CveMatch.platform_hash.in_(gone)))
        session.exec(delete(CvePlatform).where(CvePlatform.platform_hash.in_(gone)))
        cpes: dict[str, Cpe] = {}
        matchers = {h: PlatformMatcher(p, cpes) for h, p in platforms.items()}
        changed = self.match_changed(session, {h: m for h, m in matchers.items() if h in known})
        added = {h: m for h, m in matchers.items() if h not in known}
        if added:
            self.match_platforms(session, added)
        return changed

    def match_changed(self, session, matchers: dict[str, PlatformMatcher]) -> set[int]:
        """Match the CVEs whose content is not matched yet against the platforms already matched."""
        stale = session.exec(
            select(Cve.id, Cve.content_hash, Cve.matched_hash).where(
                Cve.content_hash.is_not(None),
                or_(Cve.matched_hash.is_(None), Cve.matched_hash != Cve.content_hash),
            )
        ).all()
        for start in range(0, len(stale), self.BATCH):
            batch = stale[start : start + self.BATCH]
            hashes = {h for _, content, matched in batch for h in (content, matched) if h is not None}
            session.exec(delete(CveMatch).where(CveMatch.cve_hash.in_(hashes)))
            self.match(session, [(cve_id, content) for cve_id, content, _ in batch], matchers)
            session.exec(
                update(Cve).where(Cve.id.in_([cve_id for cve_id, _, _ in batch])).values(matched_hash=Cve.content_hash)
            )
        return {cve_id for cve_id, _, _ in stale}

    def match_platforms(self, session, matchers: dict[str, PlatformMatcher]) -> None:
        """Match platforms not matched before against every CVE that names their vendor."""
        vendors = {m.vendor for m in matchers.values()} | {m.os_cpe.vendor for m in matchers.values() if m.os_cpe}
        cves = session.exec(
            select(Cve.id, Cve.content_hash)
            .where(
                Cve.content_hash.is_not(None),
                Cve.id.in_(select(CveCpeMatch.cve_id).where(CveCpeMatch.vendor.in_(vendors))),
            )
            .order_by(Cve.id)
        ).all()
        for start in range(0, len(cves), self.BATCH):
            self.match(session, cves[start : start + self.BATCH], matchers)
        session.add_all(CvePlatform(platform_hash=h) for h in matchers)

    def match(self, session, cves: list[tuple[int, str]], matchers: dict[str, PlatformMatcher]) -> None:
        configurations = self.store.configurations(session, [cve_id for cve_id, _ in cves])
        for cve_id, content in cves:
            for platform_hash, verdict in self.verdicts(configurations.get(cve_id, []), matchers).items():
                session.add(CveMatch(cve_hash=content, platform_hash=platform_hash, verdict=verdict.value))

    def read(self, session, hashes: list[str]) -> dict[str, dict[str, CveApplicability]]:
        """The verdicts of each CVE content, by platform hash."""
        verdicts: dict[str, dict[str, CveApplicability]] = {h: {} for h in hashes}
        rows = session.exec(select(CveMatch).where(CveMatch.cve_hash.in_(hashes))).all()
        for row in rows:
            verdicts[row.cve_hash][row.platform_hash] = CveApplicability(row.verdict)
        return verdicts

    @classmethod
    def verdicts(
        cls, configurations: list[CpeConfiguration], matchers: dict[str, PlatformMatcher]
    ) -> dict[str, CveApplicability]:
        """What the configurations mean for each platform they name."""
        return {h: cls.verdict(m.result(configurations)) for h, m in matchers.items() if m.named(configurations)}

    @staticmethod
    def verdict(result: bool | None) -> CveApplicability:
        if result is None:
            return CveApplicability.unknown
        return CveApplicability.affected if result else CveApplicability.not_applicable
