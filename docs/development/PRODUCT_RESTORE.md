# 產品包離線驗證與來源還原

目前的 k3s 站台交接依[站台回復與交接](../guide/operations.md#k3s-recovery)。
原始碼從公開的 Git repository clone，再切換到交接紀錄中的 revision。

## 使用方式

既有 Compose 素材包使用其原始 revision 的 checkout 核對及還原。從可信管道取得預期
revision 與 manifest SHA256，並與原包一起保留。詳細步驟見
[既有版本的離線還原手冊](https://github.com/ThreeMonth03/depositarAI/blob/1a4ba56cd2216bb32a2d89659348964ea6e50ea4/docs/development/PRODUCT_RESTORE.md#使用方式)。
