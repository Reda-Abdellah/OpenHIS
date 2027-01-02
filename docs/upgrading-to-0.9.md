# Upgrading to 0.9

For the person who runs the server. Without the `erp` profile, this version changes nothing for you: follow
[the page of 0.8](upgrading-to-0.8.md#from-082-beta) with its number.

## With Odoo (`erp` profile)

Odoo goes from version 17, which gets no correction since September 2026, to version 19, which has some until
September 2028. Its database is converted once: one minute on our trial site, more with years of deliveries. 7 GB must be
free on the disk, most of it for the time of the conversion.

**Before**, in Odoo: *Apps*, and look at those installed that are not from Odoo itself. They must exist for version 19: the
conversion refuses those that it does not know, and changes nothing.

In the folder of the platform, with its Python environment active:

```bash
make backup
git checkout -- infra/nginx/nginx.conf
git fetch --tags && git checkout <version>
pip install -r platform/requirements.txt -e libs/openhis_sdk -e platform
opm render-infra
opm nginx --no-reload
make down
make upgrade-odoo
make up-build
make health
```

`make down` is new here: without it, nginx and Orthanc may go on with their files of before.

When you forget `make upgrade-odoo`, Odoo does not start, and its log says so. Run it then: nothing is lost.

If the conversion fails, the database is as it was. Go back to the version of before, as below but with `make up` instead of
the last line, and send us the end of the message.

If it was interrupted (the server stopped, or the message says so), run `make upgrade-odoo` again before anything else: it
starts over, or does what is left.

**Look at Odoo, with a person of the pharmacy:** the stock of a few products, the last deliveries, one printed delivery slip.
Then delete the database of before, which stays on the disk until you do:

```bash
bash scripts/upgrade-odoo.sh --delete-old
docker image rm odoo:17.0 odoo:18.0 openhis-odoo-upgrade:18 openhis-odoo-upgrade:19
```

### What changes in Odoo

- Its address is `/odoo`. The links to `/web` still work, those to `/odoo/web/…` do not.
- The quantity *forecasted* no longer counts the lots that are expired. The quantity *on hand* does, as before.
- The stock, the lots, the deliveries, the orders, the invoices, the accounts and their rights stay as they are. If your site
  still had the contacts of Odoo's demonstration (created before version 0.8), the conversion deletes those that nothing uses.

### Going back

Odoo 17 cannot read the converted database. What was entered since the upgrade is lost:

```bash
make down
git checkout -- infra/nginx/nginx.conf
git checkout <the version of before>
pip install -r platform/requirements.txt -e libs/openhis_sdk -e platform
opm render-infra
opm nginx --no-reload
make build
make restore BACKUP=backups/<date>
```
