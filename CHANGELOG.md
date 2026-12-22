# Changelog

## [0.15.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.14.0...v0.15.0) (2026-12-22)


### ⚠ BREAKING CHANGES

* no sound while the assistant works ([#106](https://github.com/nestor-home/nestor-satellite-python/issues/106))

### Features

* no sound while the assistant works ([#106](https://github.com/nestor-home/nestor-satellite-python/issues/106)) ([e16afc4](https://github.com/nestor-home/nestor-satellite-python/commit/e16afc41a4844e117968a18c0ca072d930dd1035))

## [0.14.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.13.1...v0.14.0) (2026-12-22)


### ⚠ BREAKING CHANGES

* a wake turns into a conversation, the word goes whole and counts only after speech ([#103](https://github.com/nestor-home/nestor-satellite-python/issues/103))

### Features

* a wake turns into a conversation, the word goes whole and counts only after speech ([#103](https://github.com/nestor-home/nestor-satellite-python/issues/103)) ([2b968bf](https://github.com/nestor-home/nestor-satellite-python/commit/2b968bf93baa94ef1d322887963e2deb832ef25a))

## [0.13.1](https://github.com/nestor-home/nestor-satellite-python/compare/v0.13.0...v0.13.1) (2026-12-21)


### Bug Fixes

* name livekit-wakeword models livekit-v2, as the core and the other SDKs do ([#101](https://github.com/nestor-home/nestor-satellite-python/issues/101)) ([8968122](https://github.com/nestor-home/nestor-satellite-python/commit/89681227080229d123bff4a020f3f78585ce138e))

## [0.13.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.12.0...v0.13.0) (2026-12-21)


### Features

* run livekit-wakeword models trained for the household's word ([#99](https://github.com/nestor-home/nestor-satellite-python/issues/99)) ([acddd2d](https://github.com/nestor-home/nestor-satellite-python/commit/acddd2d7cfc70d815cef3a666c0facfefe890ff6))

## [0.12.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.11.0...v0.12.0) (2026-12-20)


### ⚠ BREAKING CHANGES

* acknowledgements carry their meaning ([#92](https://github.com/nestor-home/nestor-satellite-python/issues/92))

### Features

* acknowledgements carry their meaning ([#92](https://github.com/nestor-home/nestor-satellite-python/issues/92)) ([997552c](https://github.com/nestor-home/nestor-satellite-python/commit/997552c28335987aafb23c159ceefb22eba21f69))

## [0.11.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.10.0...v0.11.0) (2026-12-10)


### ⚠ BREAKING CHANGES

* reach the core through the ICE servers it gives ([#88](https://github.com/nestor-home/nestor-satellite-python/issues/88))

### Features

* reach the core through the ICE servers it gives ([#88](https://github.com/nestor-home/nestor-satellite-python/issues/88)) ([0945d8a](https://github.com/nestor-home/nestor-satellite-python/commit/0945d8ab56f60e9488fe3ef373843368652ce96e))

## [0.10.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.9.1...v0.10.0) (2026-12-09)


### ⚠ BREAKING CHANGES

* device tools, acknowledgements and the engaged set ([#83](https://github.com/nestor-home/nestor-satellite-python/issues/83))

### Features

* device tools, acknowledgements and the engaged set ([#83](https://github.com/nestor-home/nestor-satellite-python/issues/83)) ([4ec2755](https://github.com/nestor-home/nestor-satellite-python/commit/4ec2755a9a9979a795f91816cbb6099495d252d2))

## [0.9.1](https://github.com/nestor-home/nestor-satellite-python/compare/v0.9.0...v0.9.1) (2026-12-09)


### Bug Fixes

* a device without wake engines names the model format it cannot read ([#84](https://github.com/nestor-home/nestor-satellite-python/issues/84)) ([6a034e6](https://github.com/nestor-home/nestor-satellite-python/commit/6a034e60862c223814acf7d2b3f0a0bb21d8c170))
* tell speech on one thread, never holding the event loop ([#85](https://github.com/nestor-home/nestor-satellite-python/issues/85)) ([aba560a](https://github.com/nestor-home/nestor-satellite-python/commit/aba560aca8121ecd42847dd5e8585eaf5761532b))

## [0.9.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.8.1...v0.9.0) (2026-12-08)


### ⚠ BREAKING CHANGES

* listen for the household's wake word, its variants and sensitivity ([#81](https://github.com/nestor-home/nestor-satellite-python/issues/81))

### Features

* listen for the household's wake word, its variants and sensitivity ([#81](https://github.com/nestor-home/nestor-satellite-python/issues/81)) ([4544e96](https://github.com/nestor-home/nestor-satellite-python/commit/4544e9680faec0bf3fbb110e9eb8d946aad7cf69))

## [0.8.1](https://github.com/nestor-home/nestor-satellite-python/compare/v0.8.0...v0.8.1) (2026-12-08)


### Bug Fixes

* a camera offers QR pairing only with the QR reader installed ([#79](https://github.com/nestor-home/nestor-satellite-python/issues/79)) ([f735b56](https://github.com/nestor-home/nestor-satellite-python/commit/f735b56339e96613d9fa813420224e42f3053ee7))

## [0.8.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.7.0...v0.8.0) (2026-12-08)


### ⚠ BREAKING CHANGES

* one peer lifecycle, one backoff, no test-only counter ([#75](https://github.com/nestor-home/nestor-satellite-python/issues/75))

### Bug Fixes

* **deps:** require aiortc 1.17.1 and test against nestor-home 0.20.1 ([#76](https://github.com/nestor-home/nestor-satellite-python/issues/76)) ([59629e0](https://github.com/nestor-home/nestor-satellite-python/commit/59629e01546d74b0efc1def09b6ee864b13eb3f4))


### Code Refactoring

* one peer lifecycle, one backoff, no test-only counter ([#75](https://github.com/nestor-home/nestor-satellite-python/issues/75)) ([e52b471](https://github.com/nestor-home/nestor-satellite-python/commit/e52b4718afe9a4e97e583ce66f315a1e4f87bb0d))

## [0.7.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.6.0...v0.7.0) (2026-12-08)


### ⚠ BREAKING CHANGES

* wake on a word or a manual action before sending the microphone ([#71](https://github.com/nestor-home/nestor-satellite-python/issues/71))

### Features

* wake on a word or a manual action before sending the microphone ([#71](https://github.com/nestor-home/nestor-satellite-python/issues/71)) ([230ab18](https://github.com/nestor-home/nestor-satellite-python/commit/230ab181cf87ea3b33c7bd6d9018b90b2bdd4e9b))

## [0.6.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.5.0...v0.6.0) (2026-11-16)


### Features

* film and take calls in sessions the core opens ([#43](https://github.com/nestor-home/nestor-satellite-python/issues/43)) ([fc1d77f](https://github.com/nestor-home/nestor-satellite-python/commit/fc1d77f5be822cc076eda3660b9c1a9984cffefc))

## [0.5.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.4.0...v0.5.0) (2026-11-04)


### ⚠ BREAKING CHANGES

* name the software a satellite runs, and update it on request ([#26](https://github.com/nestor-home/nestor-satellite-python/issues/26))

### Features

* name the software a satellite runs, and update it on request ([#26](https://github.com/nestor-home/nestor-satellite-python/issues/26)) ([194e5a4](https://github.com/nestor-home/nestor-satellite-python/commit/194e5a46aa8f218c2fcbb79fc69e8327ea0c8ab7))

## [0.4.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.3.0...v0.4.0) (2026-11-02)


### ⚠ BREAKING CHANGES

* talk over one WebSocket link, with voice as an extra ([#16](https://github.com/nestor-home/nestor-satellite-python/issues/16))

### Features

* talk over one WebSocket link, with voice as an extra ([#16](https://github.com/nestor-home/nestor-satellite-python/issues/16)) ([55257eb](https://github.com/nestor-home/nestor-satellite-python/commit/55257eb991f66432cfde90f068a21f053d91cf56))

## [0.3.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.2.0...v0.3.0) (2026-11-01)


### ⚠ BREAKING CHANGES

* the default core URL uses port 8471.

### Bug Fixes

* use the core's port 8471 ([#12](https://github.com/nestor-home/nestor-satellite-python/issues/12)) ([a806072](https://github.com/nestor-home/nestor-satellite-python/commit/a80607283015d4a74d95e45bef435edd7efae0a7))

## [0.2.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.1.0...v0.2.0) (2026-11-01)


### ⚠ BREAKING CHANGES

* the SDK announces `nestor.satellite/1`; cores before nestor-home 0.2.0 refuse it, and devices pair again with a 0.2.0 core.

### Features

* speak nestor.satellite/1 ([#9](https://github.com/nestor-home/nestor-satellite-python/issues/9)) ([f776202](https://github.com/nestor-home/nestor-satellite-python/commit/f77620276ae7cd18be2a9c110395f046487c3afb))


### Bug Fixes

* move public URLs to nestorhome.dev ([#6](https://github.com/nestor-home/nestor-satellite-python/issues/6)) ([915a975](https://github.com/nestor-home/nestor-satellite-python/commit/915a9757f7be14b8156d10d523be6cf4fc8528b9))


### Documentation

* point to the developer documentation ([#8](https://github.com/nestor-home/nestor-satellite-python/issues/8)) ([4a3db15](https://github.com/nestor-home/nestor-satellite-python/commit/4a3db15e621a0b6a6e7f191cec1a82b0ac040707))

## [0.1.0](https://github.com/nestor-home/nestor-satellite-python/compare/v0.0.1...v0.1.0) (2026-11-01)


### Continuous Integration

* release with release-please and publish to PyPI ([2fb026b](https://github.com/nestor-home/nestor-satellite-python/commit/2fb026bdda9cd4c37f61fab5352180e210ed3ac1))
