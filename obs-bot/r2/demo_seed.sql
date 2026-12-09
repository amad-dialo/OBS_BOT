INSERT INTO clients(code,name,invoice_email) VALUES ('FM','FreshMart+','ketoan@freshmart.example');
INSERT INTO stores VALUES ('8412',1,'FM+ HBT 142 Nguyễn Du','kho.8412@freshmart.example');
INSERT INTO items(sku,fm_code,name,unit) VALUES ('OBS-SALMON','10824109','Cá hồi fillet','kg'),('OBS-THU','10824115','Cá thu khay','khay'),('OBS-TOM','10824204','Tôm sú','kg');
INSERT INTO portal_pos(po_no,store_code,po_date) VALUES ('4204008914','8412','2026-12-09');
INSERT INTO portal_po_lines(po_id,item_code,item_text,qty,unit_price) VALUES (1,'10824109','Cá Hồi',8500,520000),(1,'10824115','Cá Thu',12000,45000),(1,'10824204','Tôm Sú',6200,310000);
INSERT INTO amis_orders(amis_order_no,client_id,store_code,po_no,order_date) VALUES ('DH-000123',1,'8412','4204008914','2026-12-09');
INSERT INTO amis_order_lines(order_id,item_sku,item_text,qty,unit_price) VALUES (1,'OBS-SALMON','Cá hồi',8500,520000),(1,'OBS-THU','Cá thu',12000,45000),(1,'OBS-TOM','Tôm',6200,310000);
INSERT INTO zalo_messages(caption,image_path,image_sha256) VALUES (NULL,'samples/sample1.png','abc');
