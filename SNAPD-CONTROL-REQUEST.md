# SuSnap snapd-control request — ready to post

Post in: https://forum.snapcraft.io/c/store-requests/privileged-interfaces/
Title: Request snapd-control manual-connection for susnap

---

Hello reviewers,

I am requesting permission to publish `susnap` in the global Snap Store with the `snapd-control` plug, manual-connection only. I am not requesting auto-connection.

```yaml
name: susnap
description: Snap Store GUI for openSUSE and other non-Ubuntu distributions — search the Snap Store, list installed snaps, view details, and install, remove or refresh snaps.
snapcraft: https://github.com/SimoesCTT/susnap/blob/main/snap/snapcraft.yaml
upstream: https://github.com/SimoesCTT/susnap
upstream-relation: author and maintainer; publisher account simoes-ctt
plugs:
  snapd-control:
    interface: snapd-control
    request-type: manual-connection
    reasoning: >
      SuSnap's sole purpose is managing snaps on distributions that ship
      snapd but no Snap Store GUI (openSUSE is the motivating case; Ubuntu
      already has its own store app). All functionality — listing installed
      snaps and install/remove/refresh with progress — goes through snapd's
      REST API on /run/snapd.socket. Under strict confinement that socket is
      unreachable without snapd-control; there is no narrower interface for
      snap management, and classic confinement would be broader, not narrower.
      Search/details use the public store API and work without the plug; the
      app detects a disconnected plug and tells the user exactly how to
      connect it, so the user makes the trust decision explicitly.
```

Notes for reviewers:

- Manual connection only, deliberately: installing SuSnap grants nothing until the user runs `sudo snap connect susnap:snapd-control`, understanding it can manage snaps on their system — the same trust they place in any package-manager GUI.
- Least privilege in the app itself: it only calls snapd's find/list/install/remove/refresh endpoints, never interface connection, service control, or system configuration endpoints. Source is public at the upstream link above (9 unit tests against a fake snapd socket).
- Publisher track record in the store: ferrilint, unic, tesseract-ctt and vega-calc are live on stable under simoes-ctt.
- I understand snapd-control is super-privileged and normally reserved, and that publisher vetting may be required; I am happy to complete the Verified Accounts process. If a general-purpose store GUI still cannot be granted this in the global store, please say so plainly and I will keep distribution to the tarball/RPM — but openSUSE users currently have no GUI route to the store at all, which is the gap this fills.

Thank you for considering it.
