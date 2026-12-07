---
kind: changed
title: A NED is found by its NED id, the name of its entry point
breaking: true
audience: developer
---
`Neds.get_driver_instance`, `Neds.load` and the list of installed NEDs go by the name of the `acex.neds` entry point (`cisco-iosxe-cli`) instead of the driver's class name, as the backend now does.
