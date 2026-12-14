// SPDX-License-Identifier: GPL-2.0
#include <linux/component.h>
#include <linux/device.h>
#include <linux/module.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/sysctl.h>
#include <net/net_namespace.h>

#include "core.h"
#include "mac80211.h"

#define MIAIRDROP_PROVIDER_DEV_NAME "miairdrop-wonder-provider"

struct xiaomi_wonder_provider {
	u32 version;
	const struct wondertap_ops *ops;
};

struct xiaomi_wonder {
	struct wonder_data *wonder;
	struct mutex lock;
	struct ctl_table table[1];
	struct ctl_table_header *sysctl;
	int enabled;
};

static atomic_t wonder_claimed = ATOMIC_INIT(0);
static struct platform_device *explicit_master;
module_param(physical_name, charp, 0444);

static int xiaomi_wonder_compare_name(struct device *dev, void *data)
{
	return dev_name(dev) && strcmp(dev_name(dev), (const char *)data) == 0;
}

static int xiaomi_wonder_enable(struct ctl_table *table, int write,
				void *buffer, size_t *lenp, loff_t *ppos)
{
	struct xiaomi_wonder *ctx = container_of(table->data,
					       struct xiaomi_wonder, enabled);
	struct ctl_table local = *table;
	int value;
	int ret;

	mutex_lock(&ctx->lock);
	value = ctx->wonder && READ_ONCE(ctx->wonder->provider_ready) ? ctx->enabled : 0;
	local.data = &value;
	ret = proc_dointvec_minmax(&local, write, buffer, lenp, ppos);
	if (!ret && write) {
		if (value && (!ctx->wonder || !READ_ONCE(ctx->wonder->provider_ready)))
			ret = -ENODEV;
		else if (!value && xiaomi_wonder_writer_is_system())
			/* This module exists to enable AirDrop: ignore the cloud
			 * switch turning it off, but report success to the framework. */
			pr_info("ignored wonder_enable=0 from system_server\n");
		else
			ctx->enabled = value;
	}
	mutex_unlock(&ctx->lock);
	return ret;
}

static bool xiaomi_wonder_ops_complete(const struct wondertap_ops *ops)
{
	return ops && ops->init && ops->deinit && ops->set_freq &&
		ops->set_filter && ops->set_fixed_tx_rate && ops->set_tx_rate_mask &&
		ops->get_capabilities && ops->channel_schedule_request &&
		ops->get_mac_tsf && ops->get_channel_status_report && ops->set_station_info;
}

static int xiaomi_wonder_bind(struct device *dev)
{
	struct xiaomi_wonder *ctx = dev_get_drvdata(dev);
	struct xiaomi_wonder_provider *provider;
	struct device *pdev_dev;
	int ret;

	if (atomic_cmpxchg(&wonder_claimed, 0, 1))
		return -EBUSY;
	ret = component_bind_all(dev, NULL);
	if (ret)
		goto release_claim;
	pdev_dev = bus_find_device_by_name(&platform_bus_type, NULL,
					   MIAIRDROP_PROVIDER_DEV_NAME);
	if (!pdev_dev) {
		ret = -ENODEV;
		goto unbind;
	}
	provider = dev_get_drvdata(pdev_dev);
	if (!provider || provider->version != WONDER_VERSION_XIAOMI_1_6_5 ||
	    !xiaomi_wonder_ops_complete(provider->ops)) {
		ret = -EPROTONOSUPPORT;
		goto put_provider;
	}
	/* Only the provider ops change; the wiphy and wonder_enable persist. */
	ret = wonder_attach_provider(ctx->wonder, provider->ops, provider->version);
	if (ret)
		goto put_provider;
	put_device(pdev_dev);
	return 0;

put_provider:
	put_device(pdev_dev);
unbind:
	component_unbind_all(dev, NULL);
release_claim:
	atomic_set(&wonder_claimed, 0);
	return ret;
}

static void xiaomi_wonder_unbind(struct device *dev)
{
	struct xiaomi_wonder *ctx = dev_get_drvdata(dev);

	wonder_detach_provider(ctx->wonder);
	component_unbind_all(dev, NULL);
	atomic_set(&wonder_claimed, 0);
}

static const struct component_master_ops xiaomi_wonder_master_ops = {
	.bind = xiaomi_wonder_bind,
	.unbind = xiaomi_wonder_unbind,
};

static int xiaomi_wonder_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct component_match *match = NULL;
	struct xiaomi_wonder *ctx;
	int ret;

	ctx = devm_kzalloc(dev, sizeof(*ctx), GFP_KERNEL);
	if (!ctx)
		return -ENOMEM;
	mutex_init(&ctx->lock);
	ctx->wonder = wonder_mac80211_init();
	if (IS_ERR(ctx->wonder))
		return PTR_ERR(ctx->wonder);
	platform_set_drvdata(pdev, ctx);
	component_match_add(dev, &match, xiaomi_wonder_compare_name,
			    (void *)MIAIRDROP_PROVIDER_DEV_NAME);
	ret = component_master_add_with_match(dev, &xiaomi_wonder_master_ops, match);
	if (ret)
		goto free_wonder;
	ctx->table[0] = (struct ctl_table) {
		.procname = "wonder_enable",
		.data = &ctx->enabled,
		.maxlen = sizeof(ctx->enabled),
		.mode = 0644,
		.proc_handler = xiaomi_wonder_enable,
		.extra1 = SYSCTL_ZERO,
		.extra2 = SYSCTL_ONE,
	};
	ctx->sysctl = register_net_sysctl(&init_net, "net/wonder", ctx->table);
	if (!ctx->sysctl) {
		ret = -ENOMEM;
		component_master_del(dev, &xiaomi_wonder_master_ops);
		goto free_wonder;
	}
	return 0;

free_wonder:
	wonder_mac80211_exit(ctx->wonder);
	return ret;
}

static void xiaomi_wonder_remove(struct platform_device *pdev)
{
	struct xiaomi_wonder *ctx = platform_get_drvdata(pdev);

	unregister_net_sysctl_table(ctx->sysctl);
	component_master_del(&pdev->dev, &xiaomi_wonder_master_ops);
	wonder_mac80211_exit(ctx->wonder);
}

static struct platform_driver xiaomi_wonder_driver = {
	.probe = xiaomi_wonder_probe,
	.remove_new = xiaomi_wonder_remove,
	.driver = {
		.name = "xiaomi-wonder",
	},
};

static int __init xiaomi_wonder_init(void)
{
	int ret;

	BUILD_BUG_ON(offsetof(struct xiaomi_wonder_provider, ops) != 8);
	BUILD_BUG_ON(sizeof(struct wondertap_ops) != 11 * sizeof(void *));
	BUILD_BUG_ON(sizeof(struct wondertap_capability) != 12);
	BUILD_BUG_ON(sizeof(struct wondertap_init_params) != 56);
	ret = platform_driver_register(&xiaomi_wonder_driver);
	if (ret)
		return ret;
	explicit_master = platform_device_register_simple("xiaomi-wonder",
							  PLATFORM_DEVID_NONE,
							  NULL, 0);
	if (IS_ERR(explicit_master)) {
		ret = PTR_ERR(explicit_master);
		explicit_master = NULL;
		platform_driver_unregister(&xiaomi_wonder_driver);
		return ret;
	}
	return 0;
}

static void __exit xiaomi_wonder_exit(void)
{
	if (explicit_master)
		platform_device_unregister(explicit_master);
	platform_driver_unregister(&xiaomi_wonder_driver);
}

module_init(xiaomi_wonder_init);
module_exit(xiaomi_wonder_exit);
MODULE_DESCRIPTION("Xiaomi 15 (dada) component Wonder consumer adaptation");
MODULE_LICENSE("GPL");
