# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.9](https://github.com/rfsbraz/deleterr/compare/v0.3.8...v0.3.9) (2027-01-02)


### Bug Fixes

* **leaving-soon:** remove stale countdown labels from Plex items ([#503](https://github.com/rfsbraz/deleterr/issues/503)) ([6ccbb8a](https://github.com/rfsbraz/deleterr/commit/6ccbb8a48b71a33184328aef3c13eb6ea16c4340))

## [0.3.8](https://github.com/rfsbraz/deleterr/compare/v0.3.7...v0.3.8) (2026-12-23)


### Features

* add a move action that sends media to an archive root folder ([#485](https://github.com/rfsbraz/deleterr/issues/485)) ([c5cf309](https://github.com/rfsbraz/deleterr/commit/c5cf309d53f1739e09615b1872e60b2b2ff50d6a))
* **cli:** add --apply to execute a dry-run plan file ([#493](https://github.com/rfsbraz/deleterr/issues/493)) ([d01b87d](https://github.com/rfsbraz/deleterr/commit/d01b87d70b478b24101ce389749eb5ba1bca3d77))
* **leaving-soon:** keep titles that were removed from Leaving Soon ([#480](https://github.com/rfsbraz/deleterr/issues/480)) ([45c12e0](https://github.com/rfsbraz/deleterr/commit/45c12e09cfcc53c682d14da8b6a6dc4a21915d7a))


### Bug Fixes

* **leaving-soon:** tag the Plex item the rules matched ([#495](https://github.com/rfsbraz/deleterr/issues/495)) ([3650a55](https://github.com/rfsbraz/deleterr/commit/3650a554ce40f2164177feab2ea109ecec216be8))
* **plex-watchlist:** only count friends who have access to the server ([#491](https://github.com/rfsbraz/deleterr/issues/491)) ([6fc99de](https://github.com/rfsbraz/deleterr/commit/6fc99dea6351649bab503aad2b05a62af3c56d25))

## [0.3.7](https://github.com/rfsbraz/deleterr/compare/v0.3.6...v0.3.7) (2026-12-23)


### Features

* keep titles that are on a readable Plex watchlist ([#483](https://github.com/rfsbraz/deleterr/issues/483)) ([d1909ec](https://github.com/rfsbraz/deleterr/commit/d1909ec65b7a4de4a5a42c0fef7f08b276b4827d))
* **leaving-soon:** add leaving-&lt;N&gt;d countdown labels for Kometa overlays ([#487](https://github.com/rfsbraz/deleterr/issues/487)) ([cb7b6b5](https://github.com/rfsbraz/deleterr/commit/cb7b6b56e15e29b8aae16e8bde9ac0843ec7b440)), closes [#308](https://github.com/rfsbraz/deleterr/issues/308)
* match titles by resolution, codec and bitrate ([#482](https://github.com/rfsbraz/deleterr/issues/482)) ([e2fdd15](https://github.com/rfsbraz/deleterr/commit/e2fdd156ae603252d876168a100c6228170234fd))
* **sonarr:** add import list exclusion on delete ([#484](https://github.com/rfsbraz/deleterr/issues/484)) ([5a27013](https://github.com/rfsbraz/deleterr/commit/5a27013b8bc60a49cb1d4a617b2a0396f71ed9f6))


### Bug Fixes

* **config:** make the example Movies config pass startup validation ([#477](https://github.com/rfsbraz/deleterr/issues/477)) ([d004e76](https://github.com/rfsbraz/deleterr/commit/d004e76a6d0203528fa45548eead3399c0b45e10))
* **sonarr:** honor action_delay after skipped show deletions ([#479](https://github.com/rfsbraz/deleterr/issues/479)) ([db88361](https://github.com/rfsbraz/deleterr/commit/db88361a5a86364aa5a44403c90c08fd374ac48d))

## [0.3.6](https://github.com/rfsbraz/deleterr/compare/v0.3.5...v0.3.6) (2026-12-20)


### Features

* **action-mode:** add delete_unmonitor to keep Radarr/Sonarr entries ([#470](https://github.com/rfsbraz/deleterr/issues/470)) ([24dcf81](https://github.com/rfsbraz/deleterr/commit/24dcf810c88c488b54bd5f7fcbd3af0c6acd2fa4))
* **exclusions:** add IMDb list exclusions for public lists ([#463](https://github.com/rfsbraz/deleterr/issues/463)) ([f36c191](https://github.com/rfsbraz/deleterr/commit/f36c191ec7809f63e6e4f20b7aa1df6cca164587))
* **include:** force-delete titles by Plex label or Radarr/Sonarr tag ([#466](https://github.com/rfsbraz/deleterr/issues/466)) ([8733b71](https://github.com/rfsbraz/deleterr/commit/8733b7182f3a504a254784d0dff161931a265b14))
* **unraid:** add ca_profile.xml for Community Apps portal ([#459](https://github.com/rfsbraz/deleterr/issues/459)) ([336ff13](https://github.com/rfsbraz/deleterr/commit/336ff135615862af7ea77ebccc9fe73bbec1982a))


### Bug Fixes

* **exclusions:** re-check Plex tags after mid-pass auto-reload ([#454](https://github.com/rfsbraz/deleterr/issues/454)) ([7c3ee39](https://github.com/rfsbraz/deleterr/commit/7c3ee395f0bd8bcb905397c7f4f297ee8ac20c6c))
* **free-up:** only delete titles from the disks being freed ([#472](https://github.com/rfsbraz/deleterr/issues/472)) ([aad48eb](https://github.com/rfsbraz/deleterr/commit/aad48eba9a52c3d6b920f477af753fb8b335c6e3))
* **leaving-soon:** keep a failed delete in the collection ([#468](https://github.com/rfsbraz/deleterr/issues/468)) ([9e7c461](https://github.com/rfsbraz/deleterr/commit/9e7c4619e2fc780fe2cb3cfc7b4d574f29829216))
* **report:** bind --report-json so a symlink swap cannot redirect the write ([#456](https://github.com/rfsbraz/deleterr/issues/456)) ([30ceae8](https://github.com/rfsbraz/deleterr/commit/30ceae81a442e9c14c892a4836aee4935c5586bb))
* **sonarr:** don't report skipped show deletions as freed space ([#473](https://github.com/rfsbraz/deleterr/issues/473)) ([5b04095](https://github.com/rfsbraz/deleterr/commit/5b04095ade11595689dadfb0d0bbc410bb7baccb))
* **state:** isolate Leaving Soon timers per library rule ([#457](https://github.com/rfsbraz/deleterr/issues/457)) ([05469ec](https://github.com/rfsbraz/deleterr/commit/05469ece70f0da0ab8901f28b669603e09287403))

## [0.3.5](https://github.com/rfsbraz/deleterr/compare/v0.3.4...v0.3.5) (2026-12-15)


### Features

* **cli:** add a JSON dry-run report with --report-json ([#439](https://github.com/rfsbraz/deleterr/issues/439)) ([e687c3d](https://github.com/rfsbraz/deleterr/commit/e687c3de306d3c28254580280597504ca3ab2a83))
* **cli:** add a read only --inventory command ([#438](https://github.com/rfsbraz/deleterr/issues/438)) ([76b98c5](https://github.com/rfsbraz/deleterr/commit/76b98c5bb9001732bf946e79762a59c127b0dc8f))
* **cli:** add a read only --validate command ([#437](https://github.com/rfsbraz/deleterr/issues/437)) ([19b3dd7](https://github.com/rfsbraz/deleterr/commit/19b3dd7920387cdd87bf74d7af15912ec94b34c2))
* **collections:** treat Plex collections as one unit ([#428](https://github.com/rfsbraz/deleterr/issues/428)) ([dd1313e](https://github.com/rfsbraz/deleterr/commit/dd1313ec33ab670bc7d0612472d3d735f5430245))
* **config:** publish a JSON Schema for settings.yaml ([#436](https://github.com/rfsbraz/deleterr/issues/436)) ([6dbcc5e](https://github.com/rfsbraz/deleterr/commit/6dbcc5ec5a38770773e972e8de1cdd4b17bc8639))
* **unraid:** add a Community Applications XML template ([#417](https://github.com/rfsbraz/deleterr/issues/417)) ([abdd178](https://github.com/rfsbraz/deleterr/commit/abdd1788dc1e3e89c48b7bc2631ea5260c63bcf2))


### Bug Fixes

* **cli:** apply --dry-run in every mode ([#443](https://github.com/rfsbraz/deleterr/issues/443)) ([18a84af](https://github.com/rfsbraz/deleterr/commit/18a84affaef338e98143c39253a979e4e0eb7081))
* **cli:** print the dry-run banner when --dry-run is used alone ([#444](https://github.com/rfsbraz/deleterr/issues/444)) ([632b103](https://github.com/rfsbraz/deleterr/commit/632b10381a90753d3353e4fdf4eab9cfc3b76481))
* **leaving-soon:** apply exclude.mdblist ([#449](https://github.com/rfsbraz/deleterr/issues/449)) ([f542b98](https://github.com/rfsbraz/deleterr/commit/f542b98b7f5bb5fe14dbd8905809241cca50d18d))
* **leaving-soon:** honour the empty watch history guard ([#448](https://github.com/rfsbraz/deleterr/issues/448)) ([c411848](https://github.com/rfsbraz/deleterr/commit/c41184836a828a289d072b41d0a3448e203610c7))

## [0.3.4](https://github.com/rfsbraz/deleterr/compare/v0.3.3...v0.3.4) (2026-11-26)


### Bug Fixes

* **tracearr:** require safe identity for unclassified plays ([#411](https://github.com/rfsbraz/deleterr/issues/411)) ([dc663b8](https://github.com/rfsbraz/deleterr/commit/dc663b8ae00ce0e55a2e6cb1685daae7f1f8cb4d))


### Performance

* **history:** index watch activity once per library ([#413](https://github.com/rfsbraz/deleterr/issues/413)) ([7a81637](https://github.com/rfsbraz/deleterr/commit/7a8163751db43812cc8e310268e6d3233230631a))
* **tracearr:** cache movie provider refs by media id ([#412](https://github.com/rfsbraz/deleterr/issues/412)) ([a45d57d](https://github.com/rfsbraz/deleterr/commit/a45d57d4e843dd496c66478b965db2e6456c1840))

## [0.3.3](https://github.com/rfsbraz/deleterr/compare/v0.3.2...v0.3.3) (2026-11-25)


### Features

* **scheduler:** write run counts and add a Docker HEALTHCHECK ([#395](https://github.com/rfsbraz/deleterr/issues/395)) ([adf0b23](https://github.com/rfsbraz/deleterr/commit/adf0b2311faeed1673c18e49611a9409595dcaf3))
* **watch:** add Tracearr as an optional watch-history source ([#402](https://github.com/rfsbraz/deleterr/issues/402)) ([0d5e930](https://github.com/rfsbraz/deleterr/commit/0d5e930e6d114b8cc158f12ca36d3f376e837007))


### Bug Fixes

* don't substring-match numeric rating keys against Plex GUIDs ([#406](https://github.com/rfsbraz/deleterr/issues/406)) ([#407](https://github.com/rfsbraz/deleterr/issues/407)) ([6ae500e](https://github.com/rfsbraz/deleterr/commit/6ae500e466c336cedb55bc1ab5a5322cd9bf4682))

## [0.3.2](https://github.com/rfsbraz/deleterr/compare/v0.3.1...v0.3.2) (2026-11-09)


### Bug Fixes

* **logging:** redact configured secrets in library errors ([#386](https://github.com/rfsbraz/deleterr/issues/386)) ([8e0a0b9](https://github.com/rfsbraz/deleterr/commit/8e0a0b952d321ed68911f0afea44688c86793e23))
* **run:** isolate service failures per library ([#384](https://github.com/rfsbraz/deleterr/issues/384)) ([43ac741](https://github.com/rfsbraz/deleterr/commit/43ac7418ee7a191dfae1544fcbe90c42b655be8d))
* **scheduler:** catch up delayed runs and report missed cleanups ([#385](https://github.com/rfsbraz/deleterr/issues/385)) ([dcc6327](https://github.com/rfsbraz/deleterr/commit/dcc63271637fa7a41fb2a8bbf6c4bbc78c2f87a0))
* **state:** recover the state file from a backup and migrate old versions ([#390](https://github.com/rfsbraz/deleterr/issues/390)) ([d06667b](https://github.com/rfsbraz/deleterr/commit/d06667b463d6e2fc291acafc66a3f34aee04061e))

## [0.3.1](https://github.com/rfsbraz/deleterr/compare/v0.3.0...v0.3.1) (2026-10-30)


### Features

* **leaving-soon:** log one summary line per library with match and tag counts ([#378](https://github.com/rfsbraz/deleterr/issues/378)) ([5b1e4a1](https://github.com/rfsbraz/deleterr/commit/5b1e4a1195f9a77b1894dcf9aa6975301fa73a53))


### Bug Fixes

* **leaving-soon:** only skip the candidate scan when this entry's own items are waiting ([#377](https://github.com/rfsbraz/deleterr/issues/377)) ([af3ae50](https://github.com/rfsbraz/deleterr/commit/af3ae50f7f4a2962520ef87159f175b5e5d2db51))

## [0.3.0](https://github.com/rfsbraz/deleterr/compare/v0.2.28...v0.3.0) (2026-10-26)


### ⚠ BREAKING CHANGES

* **config:** unknown config keys now fail validation instead of warning; fix the reported key (or move it to the suggested location) before upgrading. exclude.tags is rejected; use exclude.plex_labels or exclude.radarr.tags / exclude.sonarr.tags.

### Features

* **config:** reject unknown config keys at startup ([#358](https://github.com/rfsbraz/deleterr/issues/358)) ([20aea82](https://github.com/rfsbraz/deleterr/commit/20aea82274f1ba255cd92311885919ab3fbbb1b8)), closes [#290](https://github.com/rfsbraz/deleterr/issues/290)
* **notifications:** report libraries that fail in a partial run ([#369](https://github.com/rfsbraz/deleterr/issues/369)) ([edad214](https://github.com/rfsbraz/deleterr/commit/edad214c3e4c6556ef314e34f08048d91f3433d3)), closes [#344](https://github.com/rfsbraz/deleterr/issues/344)


### Bug Fixes

* **config:** read exclude.trakt.lists in the Trakt check ([#360](https://github.com/rfsbraz/deleterr/issues/360)) ([a83dcc2](https://github.com/rfsbraz/deleterr/commit/a83dcc2127d3210c6f0d115215259882f37c3dbe))
* **config:** say which Trakt lists skip a library without credentials ([#364](https://github.com/rfsbraz/deleterr/issues/364)) ([10729ad](https://github.com/rfsbraz/deleterr/commit/10729ad26d168636b9460e175bf90b5180aee03b)), closes [#363](https://github.com/rfsbraz/deleterr/issues/363)
* **leaving-soon:** allow an hour of tolerance in the duration check ([#366](https://github.com/rfsbraz/deleterr/issues/366)) ([a5a51b0](https://github.com/rfsbraz/deleterr/commit/a5a51b0e4f34cac486e4502ac2a8bb22e7607cdb)), closes [#365](https://github.com/rfsbraz/deleterr/issues/365)
* **media-cleaner:** reset recently watched collections for each library ([#368](https://github.com/rfsbraz/deleterr/issues/368)) ([e4758a0](https://github.com/rfsbraz/deleterr/commit/e4758a01db07eafdb55138292e525414663abae7)), closes [#324](https://github.com/rfsbraz/deleterr/issues/324)

## [0.2.28](https://github.com/rfsbraz/deleterr/compare/v0.2.27...v0.2.28) (2026-10-19)


### Bug Fixes

* **dry-run:** stop recording tagged dates in state during dry runs ([#342](https://github.com/rfsbraz/deleterr/issues/342)) ([f7ac31c](https://github.com/rfsbraz/deleterr/commit/f7ac31cf62c3f8dfb70ec91ee5140950b9fb17d0))
* **scheduler:** notify and record status when a scheduled run crashes ([#343](https://github.com/rfsbraz/deleterr/issues/343)) ([a4c41a4](https://github.com/rfsbraz/deleterr/commit/a4c41a4004103c8e35f6e7dcf2ac3fb44df621bc))

## [0.2.27](https://github.com/rfsbraz/deleterr/compare/v0.2.26...v0.2.27) (2026-10-14)


### Bug Fixes

* **deps:** bump h11 to 0.16.0 for GHSA-vqfr-h8mv-ghfj ([#335](https://github.com/rfsbraz/deleterr/issues/335)) ([64f6690](https://github.com/rfsbraz/deleterr/commit/64f669090c418b151e104f49756943862b02ef31))

## [0.2.26](https://github.com/rfsbraz/deleterr/compare/v0.2.25...v0.2.26) (2026-10-13)


### Bug Fixes

* **docker:** create missing log dir, ship plexapi config and drop uv from image ([#334](https://github.com/rfsbraz/deleterr/issues/334)) ([0cc0150](https://github.com/rfsbraz/deleterr/commit/0cc015060342b3787eb010fa1a1c689ac4d389f2))
* **safety:** skip libraries with empty watch history instead of treating all items as unwatched ([#298](https://github.com/rfsbraz/deleterr/issues/298)) ([efcf84b](https://github.com/rfsbraz/deleterr/commit/efcf84bfc516cb77e458aa426b4b7e76de6c05ff))
* **startup:** keep retrying unreachable services and exit for restart ([#330](https://github.com/rfsbraz/deleterr/issues/330)) ([fe931af](https://github.com/rfsbraz/deleterr/commit/fe931af6c6625446a722f54ae0ec27a962a23fe7))

## [0.2.25](https://github.com/rfsbraz/deleterr/compare/v0.2.24...v0.2.25) (2026-10-12)


### Bug Fixes

* **collections:** use full Plex collection membership for watch threshold ([#323](https://github.com/rfsbraz/deleterr/issues/323)) ([b9c1e28](https://github.com/rfsbraz/deleterr/commit/b9c1e289c20aad2f75eef2bb121090f0df5760cc)), closes [#321](https://github.com/rfsbraz/deleterr/issues/321)
* **config:** use plex_labels instead of unsupported exclude.tags ([#316](https://github.com/rfsbraz/deleterr/issues/316)) ([451f1df](https://github.com/rfsbraz/deleterr/commit/451f1dfe8233121da00c6b1a6d40e6c7a8434de8))
* **exclusions:** check Plex tag exclusions against full item metadata ([#319](https://github.com/rfsbraz/deleterr/issues/319)) ([51a79ae](https://github.com/rfsbraz/deleterr/commit/51a79aebb3b86463e76810deed5024e17b497f13))
* **exclusions:** match exclude.studios case-insensitively ([#322](https://github.com/rfsbraz/deleterr/issues/322)) ([85187d6](https://github.com/rfsbraz/deleterr/commit/85187d6b796527415f52497bc18e07a0254aeb61)), closes [#320](https://github.com/rfsbraz/deleterr/issues/320)
* **plex:** map episode watch history to shows via grandparentKey ([#318](https://github.com/rfsbraz/deleterr/issues/318)) ([c2c6072](https://github.com/rfsbraz/deleterr/commit/c2c607264f9ceeb5123b850bf1d49c5ee8553cef))

## [0.2.24](https://github.com/rfsbraz/deleterr/compare/v0.2.23...v0.2.24) (2026-08-18)


### Bug Fixes

* **plex:** recreate leaving_soon collection when it rejects every add ([a22b58c](https://github.com/rfsbraz/deleterr/commit/a22b58c1e29a120799004219be12fde24c1d7c3f))
* **trakt:** support favorites lists via direct REST call ([#286](https://github.com/rfsbraz/deleterr/issues/286)) ([2a5654f](https://github.com/rfsbraz/deleterr/commit/2a5654fd28dbefba1fe0a77a8875f196e39ea78f))

## [0.2.23](https://github.com/rfsbraz/deleterr/compare/v0.2.22...v0.2.23) (2026-07-12)


### Features

* **on-demand:** add --free-up emergency cleanup mode ([#304](https://github.com/rfsbraz/deleterr/issues/304)) ([a6e2d59](https://github.com/rfsbraz/deleterr/commit/a6e2d594a50a19412df9b2707d3cc2141a88a176)), closes [#299](https://github.com/rfsbraz/deleterr/issues/299)

## [0.2.22](https://github.com/rfsbraz/deleterr/compare/v0.2.21...v0.2.22) (2026-07-10)


### Bug Fixes

* **leaving_soon:** only record death-row state for items actually tagged in Plex ([#302](https://github.com/rfsbraz/deleterr/issues/302)) ([a7a0ea4](https://github.com/rfsbraz/deleterr/commit/a7a0ea497e5386a7bb2072aeac4c6f9123c478c8)), closes [#300](https://github.com/rfsbraz/deleterr/issues/300) [#301](https://github.com/rfsbraz/deleterr/issues/301)

## [0.2.21](https://github.com/rfsbraz/deleterr/compare/v0.2.20...v0.2.21) (2026-06-14)


### Bug Fixes

* **leaving-soon:** look up Sonarr series by TVDB ID correctly ([#279](https://github.com/rfsbraz/deleterr/issues/279)) ([10005ea](https://github.com/rfsbraz/deleterr/commit/10005ea496fb768138aea8c99eda175ac3f76dcd))

## [0.2.20](https://github.com/rfsbraz/deleterr/compare/v0.2.19...v0.2.20) (2026-06-13)


### Bug Fixes

* **config:** validate quality_profiles exclusions without requiring tags ([#276](https://github.com/rfsbraz/deleterr/issues/276)) ([ebf5304](https://github.com/rfsbraz/deleterr/commit/ebf530427735ef0a317e95907aa716947a31490a))
* **exclusions:** match Sonarr shows against Trakt lists by tvdbId ([#274](https://github.com/rfsbraz/deleterr/issues/274)) ([412e1aa](https://github.com/rfsbraz/deleterr/commit/412e1aafa837492d2dd1bbaf3e64c13ba6169a6a))
* **leaving-soon:** retry series whose deletion was skipped instead of clearing state ([#278](https://github.com/rfsbraz/deleterr/issues/278)) ([e46a047](https://github.com/rfsbraz/deleterr/commit/e46a04734c3cad190f7fb314a9c8881d46e51f13))
* **media_cleaner:** treat missing dry_run setting as dry run ([#275](https://github.com/rfsbraz/deleterr/issues/275)) ([fcaa09b](https://github.com/rfsbraz/deleterr/commit/fcaa09b0c90ee860d28e1ac90d3eafdb3ae82c20))
* **notifications:** add timeout to SMTP connections ([#277](https://github.com/rfsbraz/deleterr/issues/277)) ([eec14b4](https://github.com/rfsbraz/deleterr/commit/eec14b4417263015c254334b60ed594e9be1230a))
* **notifications:** surface send failures in logs ([#282](https://github.com/rfsbraz/deleterr/issues/282)) ([b0b6cd8](https://github.com/rfsbraz/deleterr/commit/b0b6cd8bb42caeb999dee8b179445758f37eb4bc))
* **tautulli:** raise a clear error on invalid history responses ([#280](https://github.com/rfsbraz/deleterr/issues/280)) ([0619f87](https://github.com/rfsbraz/deleterr/commit/0619f87d0248414c09827f6ef7de6850f2333080))

## [0.2.19](https://github.com/rfsbraz/deleterr/compare/v0.2.18...v0.2.19) (2026-06-01)


### Bug Fixes

* **leaving-soon:** only count own items as saved, not a sibling entry's ([#272](https://github.com/rfsbraz/deleterr/issues/272)) ([0691625](https://github.com/rfsbraz/deleterr/commit/0691625cb614c457d758eba33370e0451c22aa99))

## [0.2.18](https://github.com/rfsbraz/deleterr/compare/v0.2.17...v0.2.18) (2026-05-30)


### Bug Fixes

* **leaving-soon:** drop saved items from collection instead of preserving them as foreign ([#270](https://github.com/rfsbraz/deleterr/issues/270)) ([44ee2de](https://github.com/rfsbraz/deleterr/commit/44ee2decb6d4e49a3a4566285f7319a4942c0173))
* **notifications:** make test notification script work ([#269](https://github.com/rfsbraz/deleterr/issues/269)) ([0b48fbf](https://github.com/rfsbraz/deleterr/commit/0b48fbf84313516227a32568be07af5ddb4fb8df))

## [0.2.17](https://github.com/rfsbraz/deleterr/compare/v0.2.16...v0.2.17) (2026-05-06)


### Bug Fixes

* **config:** retry transient connection errors during startup ([#266](https://github.com/rfsbraz/deleterr/issues/266)) ([37e660e](https://github.com/rfsbraz/deleterr/commit/37e660e92824e74dbdde8abcd8d25135a599d79c))

## [0.2.16](https://github.com/rfsbraz/deleterr/compare/v0.2.15...v0.2.16) (2026-04-06)


### Bug Fixes

* **leaving-soon:** preserve collection items from other library entries sharing the same Plex library ([#264](https://github.com/rfsbraz/deleterr/issues/264)) ([9943ecd](https://github.com/rfsbraz/deleterr/commit/9943ecd00b01de7f033dbc9c68245ef945f2976d))


### Performance

* **leaving-soon:** skip candidate scan when all death row items are waiting ([#259](https://github.com/rfsbraz/deleterr/issues/259)) ([b5a2a16](https://github.com/rfsbraz/deleterr/commit/b5a2a166258a9d5bd20d2425611601513e81b47a))

## [0.2.15](https://github.com/rfsbraz/deleterr/compare/v0.2.14...v0.2.15) (2026-03-12)


### Bug Fixes

* **leaving-soon:** stable removal dates with duplicate library names ([#257](https://github.com/rfsbraz/deleterr/issues/257)) ([81dac87](https://github.com/rfsbraz/deleterr/commit/81dac87302bd2527d34b84f8662a71fbbdba92f2))

## [0.2.14](https://github.com/rfsbraz/deleterr/compare/v0.2.13...v0.2.14) (2026-03-11)


### Features

* **plex:** add Plex as watch data provider alternative to Tautulli ([#252](https://github.com/rfsbraz/deleterr/issues/252)) ([dc94367](https://github.com/rfsbraz/deleterr/commit/dc94367a430a2474349882f779198bc13e8a9e18))

## [0.2.13](https://github.com/rfsbraz/deleterr/compare/v0.2.12...v0.2.13) (2026-03-10)


### Features

* **leaving-soon:** add duration property for explicit deletion dates ([#245](https://github.com/rfsbraz/deleterr/issues/245)) ([747e6d0](https://github.com/rfsbraz/deleterr/commit/747e6d03948ac2d1d9c5ffc68ade1948885e7425)), closes [#244](https://github.com/rfsbraz/deleterr/issues/244)
* **leaving-soon:** notification dedup, library names, and saved items ([#255](https://github.com/rfsbraz/deleterr/issues/255)) ([64cb6f1](https://github.com/rfsbraz/deleterr/commit/64cb6f14f314c7117c0a0dd3118e175320d32dc8))

## [0.2.12](https://github.com/rfsbraz/deleterr/compare/v0.2.11...v0.2.12) (2026-03-05)


### Bug Fixes

* **tautulli:** match TV show watch data by rating key ([#248](https://github.com/rfsbraz/deleterr/issues/248)) ([214262f](https://github.com/rfsbraz/deleterr/commit/214262fb40641b7d7c0d2f9f5aba7ab1f0a856ba))

## [0.2.11](https://github.com/rfsbraz/deleterr/compare/v0.2.10...v0.2.11) (2026-03-04)


### Features

* **overseerr:** protect content unwatched by requester ([#244](https://github.com/rfsbraz/deleterr/issues/244)) ([685d997](https://github.com/rfsbraz/deleterr/commit/685d99758a3552c79f653c1efc7b5c3c0f56ca0b))

## [0.2.10](https://github.com/rfsbraz/deleterr/compare/v0.2.9...v0.2.10) (2026-02-23)


### Features

* **seerr:** rename Overseerr to Seerr with backward compatibility ([#242](https://github.com/rfsbraz/deleterr/issues/242)) ([36f798c](https://github.com/rfsbraz/deleterr/commit/36f798cb875b0d73e5f702608ec351dfc05ef2a1))

## [0.2.9](https://github.com/rfsbraz/deleterr/compare/v0.2.8...v0.2.9) (2026-02-23)


### Features

* **exclusions:** add Mdblist list exclusion support ([#232](https://github.com/rfsbraz/deleterr/issues/232)) ([d3f5f62](https://github.com/rfsbraz/deleterr/commit/d3f5f62e350dfd59ee5fec3c0cf204dda9043f43))

## [0.2.8](https://github.com/rfsbraz/deleterr/compare/v0.2.7...v0.2.8) (2026-02-20)


### Bug Fixes

* **config:** warn when library-level keys are placed at root level ([#228](https://github.com/rfsbraz/deleterr/issues/228)) ([ae1b3d3](https://github.com/rfsbraz/deleterr/commit/ae1b3d330b7f349c8271cdde8a7dbfe7cb29dd16)), closes [#227](https://github.com/rfsbraz/deleterr/issues/227)
* **deleterr:** handle death row movie deletion errors gracefully ([#231](https://github.com/rfsbraz/deleterr/issues/231)) ([3f7fa8e](https://github.com/rfsbraz/deleterr/commit/3f7fa8e75b9e68950dad7eb451142b659854caa1)), closes [#227](https://github.com/rfsbraz/deleterr/issues/227)
* **media_cleaner:** fix watch data matching, collection creation, and death row logging ([#229](https://github.com/rfsbraz/deleterr/issues/229)) ([b4c426d](https://github.com/rfsbraz/deleterr/commit/b4c426d393249feca67298d4a320bde686f382a9))

## [0.2.7](https://github.com/rfsbraz/deleterr/compare/v0.2.6...v0.2.7) (2026-02-01)


### Bug Fixes

* **media_cleaner:** handle None titles in Plex item lookups ([#218](https://github.com/rfsbraz/deleterr/issues/218)) ([3038509](https://github.com/rfsbraz/deleterr/commit/3038509e4aa945d9c8b57ad709a61942cf344ffd))

## [0.2.6](https://github.com/rfsbraz/deleterr/compare/v0.2.5...v0.2.6) (2026-02-01)


### Performance Improvements

* **tautulli:** fetch all history instead of using date filter ([#216](https://github.com/rfsbraz/deleterr/issues/216)) ([634732b](https://github.com/rfsbraz/deleterr/commit/634732ba121257e34d66a50d5a6611a3b3feae85))

## [0.2.5](https://github.com/rfsbraz/deleterr/compare/v0.2.4...v0.2.5) (2026-02-01)


### Performance Improvements

* **tautulli:** eliminate unnecessary metadata API calls ([#213](https://github.com/rfsbraz/deleterr/issues/213)) ([3bdec32](https://github.com/rfsbraz/deleterr/commit/3bdec326a354ce047cd70a1be2da15c9e59805e8))

## [0.2.4](https://github.com/rfsbraz/deleterr/compare/v0.2.3...v0.2.4) (2026-02-01)


### Bug Fixes

* **leaving_soon:** improve logging when disk threshold not met ([#211](https://github.com/rfsbraz/deleterr/issues/211)) ([ef7f156](https://github.com/rfsbraz/deleterr/commit/ef7f156f26f3cdf6fbde7a7103be586a59ca821d))

## [0.2.3](https://github.com/rfsbraz/deleterr/compare/v0.2.2...v0.2.3) (2026-02-01)


### Performance Improvements

* skip Plex lookup when death row is empty ([#208](https://github.com/rfsbraz/deleterr/issues/208)) ([d87e4f5](https://github.com/rfsbraz/deleterr/commit/d87e4f5165197c90b4e98a534d302bb060cc3ee4))

## [0.2.2](https://github.com/rfsbraz/deleterr/compare/v0.2.1...v0.2.2) (2026-02-01)


### Bug Fixes

* improve Plex item matching with normalized titles and filename fallback ([#205](https://github.com/rfsbraz/deleterr/issues/205)) ([6c6653b](https://github.com/rfsbraz/deleterr/commit/6c6653bc2043b6f1b4563d8362b9d1f4f78cb303))
* prevent duplicate items in leaving_soon and deletion preview ([#207](https://github.com/rfsbraz/deleterr/issues/207)) ([c53ff3d](https://github.com/rfsbraz/deleterr/commit/c53ff3de7ee5a60fc2de6c566209e4c1a6a35908))

## [0.2.1](https://github.com/rfsbraz/deleterr/compare/v0.2.0...v0.2.1) (2026-02-01)


### Features

* add last_watched sort field and multi-level sorting ([#202](https://github.com/rfsbraz/deleterr/issues/202)) ([725b6b4](https://github.com/rfsbraz/deleterr/commit/725b6b46b48eb870f6b716ebde032a2c17c3dee6))


### Performance Improvements

* optimize long-running queries with parallelization and indexing ([#203](https://github.com/rfsbraz/deleterr/issues/203)) ([1b75d5a](https://github.com/rfsbraz/deleterr/commit/1b75d5a3b6546842de78750f7167902dbf764dfd))

## [0.2.0](https://github.com/rfsbraz/deleterr/compare/v0.1.5...v0.2.0) (2026-02-01)


### ⚠ BREAKING CHANGES

* The built-in scheduler is now enabled by default. Deleterr will run as a long-lived daemon process instead of running once and exiting.

### Features

* add leaving_soon collection and labels for scheduled deletions ([#200](https://github.com/rfsbraz/deleterr/issues/200)) ([ea23877](https://github.com/rfsbraz/deleterr/commit/ea23877b9c211ee160f28456fbd72097c81d8ffb))
* add notification system for Slack, Discord, Telegram, and webhooks ([#198](https://github.com/rfsbraz/deleterr/issues/198)) ([e0f44b1](https://github.com/rfsbraz/deleterr/commit/e0f44b11d6bbe82aa77fbbde615bcc0aabc88598))
* add preview_next option to show upcoming deletions ([#197](https://github.com/rfsbraz/deleterr/issues/197)) ([85a0824](https://github.com/rfsbraz/deleterr/commit/85a0824529e8fffa9742d64d71f0ac2cfa37d924))
* enable scheduler by default ([#188](https://github.com/rfsbraz/deleterr/issues/188)) ([c39ac38](https://github.com/rfsbraz/deleterr/commit/c39ac3826246bc9340a4435b971bf6338ac95b78))


### Bug Fixes

* add dry-run indicator to summary log messages ([#196](https://github.com/rfsbraz/deleterr/issues/196)) ([4d7c6d8](https://github.com/rfsbraz/deleterr/commit/4d7c6d8d1ec9dc674078e9fd7c13460fb418e29d))
* **tests:** add polling for Sonarr tag updates ([#193](https://github.com/rfsbraz/deleterr/issues/193)) ([36f7c61](https://github.com/rfsbraz/deleterr/commit/36f7c61b694806e5afe4395af6637ce39b008531))

## [Unreleased]

### Added

* **preview_next**: New library configuration option to preview upcoming deletions. After processing the current batch, Deleterr shows what media would be deleted on the next run. Configure with `preview_next: N` (defaults to `max_actions_per_run`, set to `0` to disable).

## [0.1.5](https://github.com/rfsbraz/deleterr/compare/v0.1.4...v0.1.5) (2026-01-29)


### Bug Fixes

* hang on config errors to prevent restart loops ([#191](https://github.com/rfsbraz/deleterr/issues/191)) ([a6104b0](https://github.com/rfsbraz/deleterr/commit/a6104b04cacaeeaa2791ff7887eb76a7c3e9286e))

## [0.1.4](https://github.com/rfsbraz/deleterr/compare/v0.1.3...v0.1.4) (2026-01-29)


### Bug Fixes

* exit with non-zero code on configuration errors ([#189](https://github.com/rfsbraz/deleterr/issues/189)) ([14c1085](https://github.com/rfsbraz/deleterr/commit/14c1085f1cdf7df56f5992aa26f1a8decd67e641))
* improve test reliability and reduce CI duplication ([#185](https://github.com/rfsbraz/deleterr/issues/185)) ([34bce7c](https://github.com/rfsbraz/deleterr/commit/34bce7c7408b4b2e02c54dc4c2fd9c3df8c55aee))

## [0.1.3](https://github.com/rfsbraz/deleterr/compare/v0.1.2...v0.1.3) (2026-01-29)


### Bug Fixes

* use PAT for release-please to trigger downstream workflows ([#183](https://github.com/rfsbraz/deleterr/issues/183)) ([c0cc866](https://github.com/rfsbraz/deleterr/commit/c0cc866e02b375d00c6b3f174db7b0422a6e0edf))

## [0.1.2](https://github.com/rfsbraz/deleterr/compare/v0.1.1...v0.1.2) (2026-01-29)


### Bug Fixes

* add missing del_movie method and __getattr__ safeguard ([#181](https://github.com/rfsbraz/deleterr/issues/181)) ([4dfc05d](https://github.com/rfsbraz/deleterr/commit/4dfc05da6c11fb24a4984a806c3d2404c563bf12)), closes [#180](https://github.com/rfsbraz/deleterr/issues/180)

## [0.1.1](https://github.com/rfsbraz/deleterr/compare/v0.1.0...v0.1.1) (2026-01-29)


### Features

* **sonarr:** Add Sonarr-specific exclusions ([#174](https://github.com/rfsbraz/deleterr/issues/174)) ([6339c65](https://github.com/rfsbraz/deleterr/commit/6339c65f928e1d45f9be4117ec7ce229350849ce))


### Bug Fixes

* **ci:** use correct parameter name for PR comment action ([#175](https://github.com/rfsbraz/deleterr/issues/175)) ([9065514](https://github.com/rfsbraz/deleterr/commit/9065514ced6d9913b472983b39acd54e170c2854))
* correct pyarr method name for disk space API ([#179](https://github.com/rfsbraz/deleterr/issues/179)) ([617b47d](https://github.com/rfsbraz/deleterr/commit/617b47d8b9b914b49fe05484736f94c145c2c208))

## [0.1.0](https://github.com/rfsbraz/deleterr/compare/v0.0.20...v0.1.0) (2026-01-25)


### ⚠ BREAKING CHANGES

* The develop branch will be deleted after migration. Users should update their local repos to track main instead.
* SSL verification is now enabled by default. Users with self-signed certificates must add ssl_verify: false to their configuration.

### Features

* Add action delay support ([579b483](https://github.com/rfsbraz/deleterr/commit/579b4830827ac18f229827492ece1be69754b9da))
* Add built-in scheduler as alternative to Ofelia ([d9197d8](https://github.com/rfsbraz/deleterr/commit/d9197d860b3574ad2d5a3c2053f81322a13292f4))
* Add built-in scheduler as alternative to Ofelia ([235ad12](https://github.com/rfsbraz/deleterr/commit/235ad128e9cf7b0c6426be5d34ec22e68b1ef1a9))
* add dockerhub image support ([28b6b44](https://github.com/rfsbraz/deleterr/commit/28b6b442cabf177dc1369bbc2fb31fb260409853))
* add dockerhub image support ([693fca4](https://github.com/rfsbraz/deleterr/commit/693fca4595d7fd8fc8576e907a8656ed83f4952b))
* Add integration testing infrastructure ([2e53995](https://github.com/rfsbraz/deleterr/commit/2e53995957f66b4439245a45a2b197ada6625153))
* Add integration testing infrastructure ([80f5741](https://github.com/rfsbraz/deleterr/commit/80f574191cc2ca907e944f9bf2a6110d2ba319e7))
* Add integration tests for Deleterr deletion functionality ([be4dde3](https://github.com/rfsbraz/deleterr/commit/be4dde34d65c4d6ad6c69bf88e7d3dce1c0005f1))
* Add interactive mode to perform controlled media deletion ([386d267](https://github.com/rfsbraz/deleterr/commit/386d2675b83292b8c417102dc57364bbfb70510d))
* Add Overseerr integration for request-based media exclusions ([6374265](https://github.com/rfsbraz/deleterr/commit/63742654a2b5ec31fede5f5d08e6e042a0044e60))
* Add Overseerr integration for request-based media exclusions ([a591ed3](https://github.com/rfsbraz/deleterr/commit/a591ed37d0dd06f3a332ee9b8a1fae9bccf462bc)), closes [#6](https://github.com/rfsbraz/deleterr/issues/6)
* Add support for disk size filter ([#67](https://github.com/rfsbraz/deleterr/issues/67)) ([81eb849](https://github.com/rfsbraz/deleterr/commit/81eb849baa956b2715b8fdcefec4a5c0610b320a))
* Add support for disk size filter ([#67](https://github.com/rfsbraz/deleterr/issues/67)) ([bcfd4a5](https://github.com/rfsbraz/deleterr/commit/bcfd4a55840adcd6298e5a9cee454d8e4e27f798))
* Add support for skipping collections with watched movies ([ad307e7](https://github.com/rfsbraz/deleterr/commit/ad307e74de926e82296933c95f4daecad99cfcf8))
* add support for sonarr with standard series type ([d3669fe](https://github.com/rfsbraz/deleterr/commit/d3669fe5f7ea22060c4dfcc84f3c190996ff6434))
* add support for sorting orders ([da68eea](https://github.com/rfsbraz/deleterr/commit/da68eea27d33536e5cb7c0041ab913a56dc4938e))
* Add support to disable plex and tautulli library updates ([9ff4441](https://github.com/rfsbraz/deleterr/commit/9ff4441393983ec9e1a4f40ae97ae17b5b0ab9a7))
* add support to exclude media by title ([3bab024](https://github.com/rfsbraz/deleterr/commit/3bab024d9a568417f0c762f1c04f715c4b258f5e))
* Add trakt config support ([043bd7b](https://github.com/rfsbraz/deleterr/commit/043bd7b5c854007ea3128ea761c06cd4fba38806))
* Add watch_status support ([8c201fa](https://github.com/rfsbraz/deleterr/commit/8c201fabb4dbeb18f13bc4dfdbfacb0d549bbd3b))
* Add watch_status support ([500afb7](https://github.com/rfsbraz/deleterr/commit/500afb740cda812655bdc7e6c6e91fae0465a691))
* Add watch_status support (Sourcery refactored) ([39cfb0f](https://github.com/rfsbraz/deleterr/commit/39cfb0f8ca85e678fa9425b5262f1639c84318f1))
* **ci:** Add Docker smoke test to catch Python compatibility issues ([44f213a](https://github.com/rfsbraz/deleterr/commit/44f213ac967501c209969a0e5dae28c739bdd6ec))
* **ci:** Add Docker smoke test to catch Python compatibility issues ([4f630ae](https://github.com/rfsbraz/deleterr/commit/4f630ae0b7e02a1bd5b8d11037423a763b9ebf1b)), closes [#164](https://github.com/rfsbraz/deleterr/issues/164)
* **ci:** add pytest coverage reporting ([6af8a6a](https://github.com/rfsbraz/deleterr/commit/6af8a6a4b32adc7bda615ad92b4b68ed917b56ee))
* **ci:** Add test coverage reporting ([9d5aa08](https://github.com/rfsbraz/deleterr/commit/9d5aa080ce69e71bfa0f8f4951feb6fe548e77c5))
* **ci:** Add test coverage reporting ([d7a4fb8](https://github.com/rfsbraz/deleterr/commit/d7a4fb89eb73c26d1d63465e358e10791583e642))
* **ci:** use coveralls ([b832cba](https://github.com/rfsbraz/deleterr/commit/b832cba81289e8f4562dc0ba96ef1552fade1960))
* **ci:** use coveralls ([31c2279](https://github.com/rfsbraz/deleterr/commit/31c2279539e5956f427c953eeaeaff9c0803fa37))
* **config:** add connections validations ([2855b5a](https://github.com/rfsbraz/deleterr/commit/2855b5a67bcca79652bc66aa4a6722403ff5ea77))
* **config:** Allow loading env in yaml ([eaf5223](https://github.com/rfsbraz/deleterr/commit/eaf522333248780ee55a15d8a044fbf543fb6aae))
* **config:** Allow loading env in yaml ([eaf5223](https://github.com/rfsbraz/deleterr/commit/eaf522333248780ee55a15d8a044fbf543fb6aae))
* **justwatch:** Add justwatch module implementation ([27f5f1e](https://github.com/rfsbraz/deleterr/commit/27f5f1ea1f73a2cd119023e30dfed40d98adc382))
* **justwatch:** Add support for justwatch ([074fec6](https://github.com/rfsbraz/deleterr/commit/074fec6996783734e11d7986cca49b2c0e71f521))
* **justwatch:** Add test coverage ([9615426](https://github.com/rfsbraz/deleterr/commit/96154268fd1a7744f085780027b9bcb9d316a32c))
* **justwatch:** Integrate JustWatch streaming availability into exclusion pipeline ([2d2839c](https://github.com/rfsbraz/deleterr/commit/2d2839c76952cbf32144a24fd72791385cedb787))
* Make SSL verification configurable ([a3a50b6](https://github.com/rfsbraz/deleterr/commit/a3a50b677a297312a6a921474c9ff8a3b5dfa484))
* override plexapi config timeout ([ef44000](https://github.com/rfsbraz/deleterr/commit/ef440004de9836dc6af8b3bd58af16142e166ca0))
* **radarr:** Add movie library type support ([350ccae](https://github.com/rfsbraz/deleterr/commit/350ccae9d0e6e2c651786c61d456ac4bbaefb42a))
* **Radarr:** Add support for radarr fields filtering ([614e3e2](https://github.com/rfsbraz/deleterr/commit/614e3e271c54b10533e4b0eae330dd54d72c9a56))
* **radarr:** Add support for radarr tags ([1bb7580](https://github.com/rfsbraz/deleterr/commit/1bb758002d1cf908f4a1fb09ba2ef044033754cf))
* **radarr:** Add support to exclude movies on deletion ([005fd1b](https://github.com/rfsbraz/deleterr/commit/005fd1b055290e92465bba01d5feb45cfc4d9362))
* Remove interactive mode ([26ffddd](https://github.com/rfsbraz/deleterr/commit/26ffddd906d4fd0fb1ba8d1ecf17e493bceeac5f)), closes [#90](https://github.com/rfsbraz/deleterr/issues/90)
* **trakt:** support excluding public user lists and special lists ([b673e5d](https://github.com/rfsbraz/deleterr/commit/b673e5d94d8079a50921f02c58bef3621d1c5214))


### Bug Fixes

* Add RawAPI mock to tests after ssl_verify parameter addition ([b448df8](https://github.com/rfsbraz/deleterr/commit/b448df85a917b49af7aeb35e1cec086d8bab8893))
* Add scripts module to gitignore exception and include missing files ([9b4546b](https://github.com/rfsbraz/deleterr/commit/9b4546be0ec1188d2185c36a2448acedab6503ed))
* Add volume permissions fix for linuxserver containers in CI ([65e1ce6](https://github.com/rfsbraz/deleterr/commit/65e1ce62da2c0fc58df30fe73118594a678c4597))
* another missing patch ([d1d515c](https://github.com/rfsbraz/deleterr/commit/d1d515c81b62f5bffcf5036bfdba3743720d15ab))
* bad catch ([7e30415](https://github.com/rfsbraz/deleterr/commit/7e30415941befaf46ae61ee1b06976bc50f5a67b))
* bad directory ([30a403b](https://github.com/rfsbraz/deleterr/commit/30a403bcc23a2be985f74227c35804dbc4f6cc28))
* check show metadata per episode ([f3e7725](https://github.com/rfsbraz/deleterr/commit/f3e7725b70e595c42c9c18c832215ddf1578b74b))
* check show metadata per episode ([9af8651](https://github.com/rfsbraz/deleterr/commit/9af865119119f56de49d610cf6a5ca7f7d22c637))
* **ci:** Handle fork PRs gracefully in workflows ([e69c8c4](https://github.com/rfsbraz/deleterr/commit/e69c8c487ef45434ed307236b635cda56be3d660))
* **ci:** Pin Python version to 3.12 ([0ed1c60](https://github.com/rfsbraz/deleterr/commit/0ed1c6019900171132433e13e26087594bc5d78b))
* **ci:** Pin Python version to 3.12 and update SonarCloud action ([7dc9ff3](https://github.com/rfsbraz/deleterr/commit/7dc9ff3579dde9edee66db18b55a9e777596da74))
* **ci:** Pin Python version to 3.12 in integration_tests job ([a46de8a](https://github.com/rfsbraz/deleterr/commit/a46de8a3ba366107349b852d68df7a894d472e76))
* config path ([2f4db70](https://github.com/rfsbraz/deleterr/commit/2f4db70c59a4546588aea75d2a0ae8435b495afa))
* **config:** Fix not being able to set just added_at_threshold or last_watched_threshold ([7e3c860](https://github.com/rfsbraz/deleterr/commit/7e3c860b43a800c1b8c5c506c3d206e2ad081c68))
* **config:** Fix not being able to set just added_at_threshold or last_watched_threshold ([bc64054](https://github.com/rfsbraz/deleterr/commit/bc640545f4cf7261ed5ddd9f26eee963f09c6dc1))
* conflicting variable name ([050be06](https://github.com/rfsbraz/deleterr/commit/050be0628520a60f4ad3ba48dedfcc1e4fef0b0f))
* delay not being taken into account ([2b85e8b](https://github.com/rfsbraz/deleterr/commit/2b85e8b2c74dd698f20516f6e3663d8250c8a05c))
* Disable certificate verication to support local secured connections ([a9ded2c](https://github.com/rfsbraz/deleterr/commit/a9ded2c69552be274ece6a15d9e91bc45b452d5c))
* Downgrade simple-justwatch-python-api to 0.13 for Python 3.9 compatibility ([915dbb7](https://github.com/rfsbraz/deleterr/commit/915dbb7f3adee9c598917f5ba9420e639c11c8ac))
* duplicate test name ([5ffd6c9](https://github.com/rfsbraz/deleterr/commit/5ffd6c94d565252ca7318e1d058b43ec742b05a9))
* Ensure root folders exist before adding media in seeders ([2de431c](https://github.com/rfsbraz/deleterr/commit/2de431c29bdb85bc70d4fc24e4ce9da6af8d667c))
* ensure sonarr and radarr are well formatted ([ff989a6](https://github.com/rfsbraz/deleterr/commit/ff989a6c11782d9a8e8d3c185ffcc83191bbfc68))
* failed to unpack trakt dictionary ([4ab9a56](https://github.com/rfsbraz/deleterr/commit/4ab9a56842b2207f7eb2d998bd7820e09658a0ad))
* Failing tests ([8d91dbe](https://github.com/rfsbraz/deleterr/commit/8d91dbea030af1201b1a3c7183558be4b2732154))
* failing to check movie metadata ([3cd27e4](https://github.com/rfsbraz/deleterr/commit/3cd27e4c665be67e3f617d3a4ebaab7b03f4d59b))
* filter shows by series not taking library config into account ([bd91e76](https://github.com/rfsbraz/deleterr/commit/bd91e7698ad175143a5e11a84f7973a31d2eaa16))
* Fix crashing when disk size wasn't set ([aa3b2fe](https://github.com/rfsbraz/deleterr/commit/aa3b2fe5a9c0c7584d5ed2e3ad5129742bb44926))
* Fix crashing when disk size wasn't set ([37dc200](https://github.com/rfsbraz/deleterr/commit/37dc200c64d8e1c0284f538bcbaef335e1e63b7e))
* Fix missing patch in tests ([7222c8a](https://github.com/rfsbraz/deleterr/commit/7222c8a4fb4512c021a67913d921495cae91f12e))
* Fix monitored status check bug and add comprehensive tests ([24740c4](https://github.com/rfsbraz/deleterr/commit/24740c462aa94c2a10e276ef75eb1c339a24688e))
* Fix process_movies argument mismatch in integration test ([24b0556](https://github.com/rfsbraz/deleterr/commit/24b0556414c2553ae45787ae6c5d92e87fcacbaf))
* Fix unit tests for radarr changes ([43f097e](https://github.com/rfsbraz/deleterr/commit/43f097e0b66778c7e734a93d6f58d37216af1a68))
* Fixes crash when tautulli returned no items ([aaa43c9](https://github.com/rfsbraz/deleterr/commit/aaa43c98696eb4457e555b066fa17c5c710801d8))
* Fixes crash when tautulli returned no items ([56c2525](https://github.com/rfsbraz/deleterr/commit/56c25255d18d904cd576b0b556b7942e29aa7aa5))
* handle some edges cases when deleting episodes ([6af63e6](https://github.com/rfsbraz/deleterr/commit/6af63e6b61233bd20ee7ad44992602d03f33e064))
* hardcoded plex library name ([68cf04f](https://github.com/rfsbraz/deleterr/commit/68cf04f6a82731491689c38b4b0d966c21e69789))
* Improve integration test reliability and error handling ([0f5d8dc](https://github.com/rfsbraz/deleterr/commit/0f5d8dc8a7d23e683dd40ca624c8a81c77b6f5c9))
* Include scheduler section in auto-generated docs ([b2f4865](https://github.com/rfsbraz/deleterr/commit/b2f48650b6a42dc413e45c8c9f68ba44483f6db2))
* Install cargo and rust ([28a0192](https://github.com/rfsbraz/deleterr/commit/28a01920f4d94a98eddd5b476e6271705864b986))
* Install cargo and rust ([fc5fba0](https://github.com/rfsbraz/deleterr/commit/fc5fba0e78996a0e2b3425d03bede6bdeefcd73e))
* keyerror for items missing tvdb identifiers ([ddacf34](https://github.com/rfsbraz/deleterr/commit/ddacf34890f0cd1043724c29f52edb8c7460b055))
* load config from the docker root ([6159e52](https://github.com/rfsbraz/deleterr/commit/6159e52d484d7f6377f81331d1625eb875d92240))
* load config was a class method ([9cf95c4](https://github.com/rfsbraz/deleterr/commit/9cf95c40f64eb05d8c7a94f215c4d9f7d5e4c9c1))
* Make SSL verification configurable ([ecf94d7](https://github.com/rfsbraz/deleterr/commit/ecf94d76c253ad3e57934692cd56e2d9c3edaf40))
* Make tag matching case-insensitive in DRadarr ([a146c48](https://github.com/rfsbraz/deleterr/commit/a146c4854fdaee8aa51b27949f5ba8fafe943fa3))
* missing load config path ([7afede7](https://github.com/rfsbraz/deleterr/commit/7afede7a0743d294803a3346ddd1717a000f688f))
* missing sort case ([07c0ab0](https://github.com/rfsbraz/deleterr/commit/07c0ab0346917b3df3952cd7a909d27f6d73a572))
* missing year from tautulli ([7b587ad](https://github.com/rfsbraz/deleterr/commit/7b587ad4388ad0ebab3ed1814780c357a21f8bc7)), closes [#32](https://github.com/rfsbraz/deleterr/issues/32)
* pdb trace ([ac1cee6](https://github.com/rfsbraz/deleterr/commit/ac1cee61ec625144b2df20741a99cd5138c6c1bf))
* Prevent trakt list retrieval from crashing the application ([3eecebf](https://github.com/rfsbraz/deleterr/commit/3eecebf780b38de2f237b547fa7220622188bed9))
* provide defaults to sort ([ec30203](https://github.com/rfsbraz/deleterr/commit/ec302038336a02aedaebc3ffba780cfe579b8c34))
* pyarr does not support deleting a shows' files ([cc8843b](https://github.com/rfsbraz/deleterr/commit/cc8843b0b21ce5e1b7cd0816b771c4a7a74c0aa3))
* radarr space not being properly considered ([7864ceb](https://github.com/rfsbraz/deleterr/commit/7864ceb0cd53bfb0bad06e026653cc6984c42672))
* **radarr:** files not being deleted from disk ([9fa8171](https://github.com/rfsbraz/deleterr/commit/9fa8171e89899c2ea6bbf6017c0954388d28f14d))
* read config in utf8 ([f67c05d](https://github.com/rfsbraz/deleterr/commit/f67c05d6ee2d9b325d805cd90041fa7334a7d081))
* **refactor:** Fix some broken references ([83242fa](https://github.com/rfsbraz/deleterr/commit/83242fa955d440886a16a12e8c8fb16af40f8177))
* **refactor:** Fix test not running ([111bbff](https://github.com/rfsbraz/deleterr/commit/111bbff8e2dc9ab468ec9b8e094093ec7842d68e))
* Remove references to non-existent deleterr.arrs module ([0a816a8](https://github.com/rfsbraz/deleterr/commit/0a816a884e8bb659b7d52c511caec047c98864c8))
* Replace mutable default argument with None ([8599c45](https://github.com/rfsbraz/deleterr/commit/8599c451661506f6c76599286acaf5e2192e8f81))
* Replace mutable default argument with None ([c97c7c1](https://github.com/rfsbraz/deleterr/commit/c97c7c1f14aebf3168b777165213cc00c01711d1))
* Revert to correct Radarr exclusion list endpoint (/api/v3/exclusions) ([161b21e](https://github.com/rfsbraz/deleterr/commit/161b21e9d65b172bfdfe5908cf0ce79b4f8c2359))
* settings filename ([8aeb5cb](https://github.com/rfsbraz/deleterr/commit/8aeb5cb6c18ec2cd21f8dac90c86f647983e0ba1))
* shows without identifier returned from tautulli ([7dabd43](https://github.com/rfsbraz/deleterr/commit/7dabd43d4c8275e13637feb9d9493cd2a4e8fd12))
* temporarily using custom pytulli fork ([5f2b7bc](https://github.com/rfsbraz/deleterr/commit/5f2b7bc27b7163dff0a7337ad5f41778b8b105f9))
* tests not running ([f935b8c](https://github.com/rfsbraz/deleterr/commit/f935b8c7239d47706ecb312d59b87e39666bec01))
* trakt watchlist not working ([052ef39](https://github.com/rfsbraz/deleterr/commit/052ef3918581998cc88af9fe5bfe021f4b04f4fe))
* **trakt:** Fix Trakt lists without items crashing ([bfaa87d](https://github.com/rfsbraz/deleterr/commit/bfaa87df4ab40cfbbbc1b594fdfc37b2c3ddc203))
* **trakt:** Fix Trakt lists without items crashing ([96dddb4](https://github.com/rfsbraz/deleterr/commit/96dddb45ab108d3552bce0cea56429eae60d2c64))
* **trakt:** missing a return parameter ([48a2a7e](https://github.com/rfsbraz/deleterr/commit/48a2a7e0f25b69fef2d0978d0ea31f117fe9b9ca))
* unmatched elif ([797003e](https://github.com/rfsbraz/deleterr/commit/797003ec75d2cd5495b4622374f4e0c4a73f6c9d))
* Update DELETE endpoint URL for Radarr exclusion list cleanup ([0708584](https://github.com/rfsbraz/deleterr/commit/07085843c2021dbc2273222c98bcdb5b77d53893))
* Update JustWatch API usage for v0.13 compatibility ([7f5146d](https://github.com/rfsbraz/deleterr/commit/7f5146d147e7ed3c5afebd8c932e86dd98330f7b))
* Use 'docker compose' v2 command in conftest.py subprocess calls ([0c73756](https://github.com/rfsbraz/deleterr/commit/0c73756e5b5e091d06462a352710f0c963dc6a2e))
* Use 'docker compose' v2 command instead of 'docker-compose' ([5a19cc5](https://github.com/rfsbraz/deleterr/commit/5a19cc5188f0257b20ce0e94121eccf145cb83e9))
* Use correct Radarr API endpoint for import list exclusions ([175c8cc](https://github.com/rfsbraz/deleterr/commit/175c8cc8aa9380cfb845359092b7ce1a40dcfa65))
* Use raw API for exclusion list test since pyarr lacks support ([d6bce1a](https://github.com/rfsbraz/deleterr/commit/d6bce1ad4236df615f1ac126ad56823dc9f51b43))
* Use real TMDb/TVDB IDs and add retry logic for integration tests ([2465d85](https://github.com/rfsbraz/deleterr/commit/2465d85976b7aaf4038cc7e53d45b8df0f855818))
* Use separate volumes for movies/tv and add retry logic for root folders ([6cb5f40](https://github.com/rfsbraz/deleterr/commit/6cb5f403bdee7a06f56333ec5249953181ed713c))
* **workflow:** Fix docker image not including the right directory ([c6e8a34](https://github.com/rfsbraz/deleterr/commit/c6e8a34abdd4c7cb4cc840de36445331932cb134))
* wrong default for missing year in metadata ([4317709](https://github.com/rfsbraz/deleterr/commit/4317709312d050d48ed5b7b77ec9188c63b38a82)), closes [#32](https://github.com/rfsbraz/deleterr/issues/32)
* Wrong ids used for item matching ([0d66733](https://github.com/rfsbraz/deleterr/commit/0d66733412e110cf1ad5ce43e34bbcf132dba9e6))
* Wrong ids used for item matching ([200b01a](https://github.com/rfsbraz/deleterr/commit/200b01a467c4b66600c3cc353032d43d9b5b5f5f))
* wrong tag argument name ([70760e4](https://github.com/rfsbraz/deleterr/commit/70760e44c163eaa7bd0bbaaba55ab19cbee24acb))
* wrong tag argument name ([db26e0a](https://github.com/rfsbraz/deleterr/commit/db26e0a5cc4b42884ba881393819f7dbdbd996ee))
* yet another path fix ([5a16aed](https://github.com/rfsbraz/deleterr/commit/5a16aed42f25eb83c3182b24887a1e563619b30b))


### Miscellaneous Chores

* Migrate to trunk-based development ([#169](https://github.com/rfsbraz/deleterr/issues/169)) ([17d8d5f](https://github.com/rfsbraz/deleterr/commit/17d8d5f2699a67993bd43c96ee93037ea9b16cec))

## [0.0.20] - 2026-01-19

### Added
- Radarr-based exclusions for movie libraries (#115)
  - Exclude by Radarr tags
  - Exclude by quality profile
  - Exclude by file path
  - Exclude by monitored status
- ARM64 Docker image support for Raspberry Pi and Apple Silicon
- Better show matching with improved title comparison
- Security policy (SECURITY.md) with vulnerability reporting guidelines
- Contributing guidelines (CONTRIBUTING.md)

### Changed
- SSL verification is now configurable via `ssl_verify` setting (defaults to `false`)
- Pinned pytest-mock dependency to 3.14.1 for reproducible builds

### Fixed
- Wrong IDs used for item matching
- Wrong tag argument name in tag filtering
- Failing tests
- Prevent Trakt list retrieval from crashing the application
- Mutable default argument in `get_plex_item()` function
- Build process - install cargo and rust for dependencies

### Security
- SSL verification is now configurable, defaulting to disabled for backwards compatibility with self-signed certificates

## [0.9.0] - Previous Release

For changes prior to this changelog, please see the [GitHub Releases](https://github.com/rfsbraz/deleterr/releases) page.
