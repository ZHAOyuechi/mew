SET NAMES utf8mb4;

INSERT INTO faq (question, answer, category) VALUES
('退货政策是什么？','签收后7天内，商品未使用、包装和配件齐全可申请退货，定制商品除外。','售后'),
('运费是多少？','普通配送每单收取8元，实付满99元免运费。','配送');

INSERT INTO conversations (user_id, status) VALUES ('demo-visitor', '已转人工');
SET @cid = LAST_INSERT_ID();
INSERT INTO messages (conversation_id, role, content, tool_calls, tool_call_id) VALUES
(@cid, 'user', '杯盖破损，请帮我建个售后工单。', NULL, NULL),
(@cid, 'assistant', NULL, JSON_ARRAY(JSON_OBJECT('id','demo-call','type','function',
  'function',JSON_OBJECT('name','create_ticket','arguments','{"description":"杯盖破损","ticket_type":"售后"}'))), NULL),
(@cid, 'tool', '{"status":"success","data":{"ticket_no":"T20260701008"}}', NULL, 'demo-call'),
(@cid, 'assistant', '已为您登记售后工单 T20260701008，等待人工处理。', NULL, NULL);
INSERT INTO tickets (ticket_no, conversation_id, description, ticket_type)
VALUES ('T20260701008', @cid, '杯盖破损', '售后');
