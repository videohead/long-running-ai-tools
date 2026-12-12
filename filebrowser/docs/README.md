# File Browser documentation

Within Core Services, this documentation describes the vendored file-management
application. File Browser is a human convenience for browsing `/opt`; it is not
the implementation or delegation engine for project-work sessions. Long-running
changes and validation belong to Agent Framework and Ubuntu MCP.

The upstream application is archived. Keep it behind the established proxy and
leave command execution disabled. For the supported implementation path, see
[`../../docs/long-running-project-work.md`](../../docs/long-running-project-work.md).

<p align="center">
  <img src="../branding/banner.png" width="550"/>
</p>

> [!WARNING]
>
> **File Browser is archived on 2026-09-01.** There will be no further releases and no security fixes. Existing releases and Docker images stay online. For the known unaddressed security issues and hardening guidance, read the [README](../README.md#security).

File Browser provides a file managing interface within a specified directory and it can be used to upload, delete, preview and edit your files. It is a **create-your-own-cloud**-kind of software where you can just install it on your server, direct it to a path and access your files through a nice web interface.

![Preview](static/example.gif)

## Contents

- [Installation](installation.md)
- [Customization](customization.md)
- [Authentication](authentication.md)
- [Command Execution](command-execution.md)
- [Deployment](deployment.md)
- [Troubleshooting](troubleshooting.md)
- [Command Line Usage](cli/filebrowser.md)

Project-level documents live in the repository root: [README](../README.md), [Building File Browser](../CONTRIBUTING.md), [Security Policy](../SECURITY.md), [Code of Conduct](../CODE-OF-CONDUCT.md), [Changelog](../CHANGELOG.md) and [License](../LICENSE).

## Features

- **Easy Login System**

  ![Login screen](static/1.jpg)

- **Sleek Interface**

  ![File listing](static/2.jpg)

- **User Management**

  ![User management](static/3.jpg)

- **File Editing**

  ![File editor](static/4.jpg)

- **Custom Commands**

  ![Command runner](static/5.jpg)

- **Customization**

  ![Customization settings](static/6.jpg)
